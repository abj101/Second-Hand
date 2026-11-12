"""The runner: observe, decide, act, journal, one decision at a time, writing the files the live viewer reads.
  python -m player.run --state PATH | --boot --run NAME [--decisions N] [--model TAG] [--live] [--goal TEXT]"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from agent.env_pyboy import PyBoyEnv, find_rom
from agent.model import Ollama
from agent.observer import wait_settled
from player import act, card, decide, teacher
from player.journal import Journal
from player.letters import Letters
from player.looks import LookTable
from player.map import Map
from player.review import Reviewer
from player.senses import Senses

MODEL, GPU_LIMIT_MB, STALLS, NONES = "gemma4:e4b-it-q4_K_M", 1536, 3, 3  # STALLS: wakes in a row before the teacher checks the card; NONES: invalid replies in a row that end the run


@dataclass
class Sensed:
    env: object; senses: object; view: object; map: object; looks: object; letters: object; journal: object
    layouts: dict; texts: list; goal: str; step: int
    frame: object = None; asked: set = field(default_factory=set); unread: list = field(default_factory=list)
    objectives: list = field(default_factory=list); lessons: list = field(default_factory=list)  # the reviewer's open objectives and shown lessons (the card reads them)
    tried: set = field(default_factory=set)  # (area, cell) of guesses and talk targets already walked to once: not offered again


def runs_dir(): return Path(os.getenv("AVATAR_RUNS", "runs"))


def seed_stores(folder, root=None):
    """Copy the v2 looks store (with its crops) and the letter table into a run folder, so a run never writes the shared files."""
    folder, root = Path(folder), Path(root or runs_dir())
    folder.mkdir(parents=True, exist_ok=True)
    for src, dst in ((root / "looks" / "pokemon_red.v2.jsonl", "looks.jsonl"), (root / "letters" / "pokemon_red.v2.jsonl", "letters.jsonl")):
        if src.exists() and not (folder / dst).exists(): shutil.copy2(src, folder / dst)
    crops = root / "looks" / "pokemon_red.v2.crops"
    if crops.exists() and not (folder / "looks.crops").exists(): shutil.copytree(crops, folder / "looks.crops")


def open_model(tag, folder):
    """An Ollama whose calls land in <folder>/calls.jsonl with the decision step (the viewer's footer and per-step call list)."""
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    def log(row):
        with (folder / "calls.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({**row, "step": getattr(model, "step", 0)}, default=str) + "\n")
    model = Ollama(tag, log=log, image_dir=folder / "images")
    return model


def gpu_used_mb():
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30).stdout
    return max((int(x) for x in out.split()), default=0)


def _observe(s):
    settle = wait_settled(s.env)
    s.frame, s.view = settle.frame, s.senses.view(settle.frame)
    if s.view.area_cut: s.map.moved("A", "cut", s.view, s.step)
    elif s.view.layout == "open": s.map.see(s.view, s.step)


def _label(s, model):
    """The teacher's first look at new looks: up to 16 on screen that have no label yet go out as one numbered sheet; answers are stored as guesses."""
    fresh = []
    for r, row in enumerate(s.view.cells):
        for c, l in enumerate(row):
            if (c, r) != (4, 4) and l not in s.asked and ((s.looks.label(l) or ('wall',))[0] == 'wall') and l not in (x[0] for x in fresh): fresh.append((l, (c, r)))
    fresh = fresh[:16]
    s.asked.update(l for l, _ in fresh)
    tiles = {l: s.frame.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)) for l, (c, r) in fresh}
    for look, kind in teacher.label_looks(model, tiles).items(): s.looks.set_label(look, kind, "guess", step=s.step)


def _teach(s, model, wake, stalled):
    """The teacher's turns after a wake: label new looks, read an unreadable text, check the card after three stalled wakes. Returns the checker's note or None."""
    note = None
    if s.unread:
        frame, glyphs = s.unread[-1]; s.unread.clear()
        said = teacher.read_text(model, frame)
        if said: s.letters.learn(glyphs, said, step=s.step, source="guess")
    if stalled >= STALLS:
        verdict = teacher.check(model, s.frame, card.card(s, card.options(s)))
        if not verdict["agree"] and verdict["wrong"]: note = verdict["wrong"]
    return note


def play(env, model, folder, *, goal, decisions, on_decision=None):
    folder = Path(folder); mem = folder / "memory"; (folder / "frames").mkdir(parents=True, exist_ok=True); mem.mkdir(exist_ok=True)
    looks = LookTable(folder / "looks.jsonl", folder.name); rv = Reviewer(folder, runs_dir() / "lessons" / "player.jsonl", folder.name); wrote = 0
    s = Sensed(env, Senses(), None, Map(mem, looks), looks, Letters(folder / "letters.jsonl"), Journal(mem / "journal.jsonl"), {}, [], goal, 0)
    s.lessons = rv.shown[-3:]
    env.listen(s.senses.listen); s.senses.listen(env.screenshot(), 0)
    press, pressed = env.press, []
    def logged(key, *a, **k): pressed.append(key); return press(key, *a, **k)
    env.press = logged
    stalled = False
    out, nones, stalls, stop = {"decisions": 0, "stop": "decisions"}, 0, 0, None
    try:
        for n in range(1, decisions + 1):
            s.step, model.step, calls, pressed[:], stalled = n, n, getattr(model, "seq", 0), [], False
            _observe(s)
            if s.view.layout != "open" and s.view.layout not in s.layouts: s.layouts[s.view.layout] = teacher.label_layout(model, s.frame)  # a guess, by the first sight of a layout
            if act.settle_text(env, s): _observe(s)
            if s.view.layout == "open": _label(s, model)
            opts = card.options(s); text = card.card(s, opts)
            s.frame.save(folder / "frames" / f"{n:06d}.png")
            d = decide.decide(model, text, len(opts))
            row = {"step": n, "screen": card.kind(s), "place": (s.map.area and s.map.region()) or s.map.area, "tile": list(s.map.pos), "frame": f"frames/{n:06d}.png"}
            if d is None:
                nones += 1; entry = s.journal.open(n, "no valid reply", "", "no_change")
                s.journal.close(entry, wake="no_progress", effects=["no_change"], outcome="no valid reply")
                row.update(choice={"verb": "none", "target": None, "why": "", "text": "no valid reply"}, outcome={"effects": [], "wake": "no_valid_reply"})
                if nones >= NONES: stop = "3 invalid replies in a row"
            else:
                nones, option = 0, opts[d.do - 1]
                entry = s.journal.open(n, option.text, d.note, d.expect)
                wake = act.carry_out(env, s, option, d.keys or (["A"] if option.kind == "buttons" else []))
                if wake.kind == "finished" and d.expect not in wake.effects: wake.kind = "expectation_failed"
                s.journal.close(entry, wake=wake.kind, effects=wake.effects, outcome=wake.detail)
                stalls = stalls + 1 if wake.kind in ("no_progress", "expectation_failed") else 0; stalled = stalls >= STALLS
                note = _teach(s, model, wake, stalls)
                if stalls >= STALLS: stalls = 0
                if note: s.journal.open(n, "teacher check: " + note[:80], "", "no_change")
                row.update(choice={"verb": option.kind, "target": str(option.target), "why": d.note, "text": option.text}, outcome={"effects": wake.effects, "wake": wake.kind})
            rv.step(model, s, stalled)
            row.update(calls=getattr(model, "seq", 0) - calls, ms=round(d.ms) if d else 0)
            with (folder / "trace.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
            with (folder / "presses.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": n, "keys": list(pressed)}) + "\n")
            (mem / "notebook.json").write_text(json.dumps({"quests": rv.quests(), "focus": row["choice"]["text"], "notes": s.journal.lines(6)}, ensure_ascii=False), encoding="utf-8")
            with (mem / "texts.jsonl").open("a", encoding="utf-8") as f: f.writelines(json.dumps({"step": n, "text": x}, ensure_ascii=False) + "\n" for x in s.texts[wrote:])
            wrote = len(s.texts); s.map.save()
            out["decisions"] = n
            if stop: out["stop"] = stop; break
            if on_decision and on_decision(n, row): out["stop"] = "stopped by on_decision"; break
    finally:
        env.press = press
    return out


def _boot(env):
    """Power-on to the first text box: START and A through the title, as the one reflex this needs."""
    from player.senses import layout
    for i in range(60):
        env.press("START" if i % 2 == 0 else "A", 16); settle = wait_settled(env)
        if layout(settle.frame) != "open": return


def run_continuous(host, publisher, work):
    from threading import Event, Thread
    cancelled, finished, result = Event(), Event(), []
    def worker():
        try: result.append(work(host.env))
        except BaseException as error: result.append(error)
        finally: finished.set(); host.stop()
    thread = Thread(target=worker, name="agent", daemon=True); thread.start()
    try: host.run(publisher.publish)
    except KeyboardInterrupt: print("interrupted", flush=True)
    finally: cancelled.set(); host.stop(); thread.join(timeout=1); publisher.close(timeout=1)
    if result and isinstance(result[0], BaseException): raise result[0]
    return result[0] if result else {}


def main(argv=None):
    ap = argparse.ArgumentParser()
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--state", type=Path); where.add_argument("--boot", action="store_true")
    ap.add_argument("--run", required=True); ap.add_argument("--decisions", type=int, default=100)
    ap.add_argument("--model", default=MODEL); ap.add_argument("--live", action="store_true")
    ap.add_argument("--goal", default="Make progress in the game.")
    a = ap.parse_args(argv)
    used = gpu_used_mb()
    if used > GPU_LIMIT_MB:
        print(f"refusing to start: {used} MB of GPU memory is already in use (limit {GPU_LIMIT_MB} MB); another model session may be running", file=sys.stderr)
        return 2
    folder = runs_dir() / a.run; seed_stores(folder)
    model, state = open_model(a.model, folder), str(a.state) if a.state else None
    def work(env):
        if a.boot: _boot(env)
        result = play(env, model, folder, goal=a.goal, decisions=a.decisions)
        print(json.dumps(result), flush=True)
        return result
    if a.live:
        from agent.env_pyboy import ProcessPyBoyHost
        from scripts.watch_run import FramePublisher
        publisher = FramePublisher(folder)
        try: host = ProcessPyBoyHost(find_rom(), state=state)
        except BaseException: publisher.close(); raise
        run_continuous(host, publisher, work)
    else:
        env = PyBoyEnv(find_rom(), state=state)
        try: work(env)
        finally: env.close()
    return 0


if __name__ == "__main__": raise SystemExit(main())
