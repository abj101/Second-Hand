"""The runner: observe, decide, act, journal, one decision at a time, writing the files the live viewer reads.
  python -m player.run --state PATH | --boot --run NAME [--decisions N] [--model TAG] [--live] [--goal TEXT]"""
import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from PIL import ImageChops

from agent.env_pyboy import PyBoyEnv, find_rom
from agent.model import Ollama
from agent.observer import wait_settled
from player import act, card, decide, eyes as eyemod, teacher
from player.journal import Journal
from player.letters import CURSORS, TOKENS, Letters
from player.looks import LookTable
from player.map import Map
from player.records import Records
from player.quest import Quests
from player.review import Reviewer, _garbled, _letters
from player.senses import Senses
from player.watch import Watchers, health

MODEL, GPU_LIMIT_MB, NONES = "gemma4:e4b-it-q4_K_M", 1536, 3  # NONES: invalid replies in a row that end the run
CAPTION_CELLS, ORDER_CAP = 20, 25  # cells an area needs before the teacher captions it; decisions one order may continue without the decider
ORDER_ENDS = ("arrived", "surprise", "route_failed", "blocked", "no_progress", "low_health")  # the wakes that end a standing order (new text ends it outside a battle)


@dataclass
class Sensed:
    env: object; senses: object; view: object; map: object; looks: object; letters: object; journal: object
    layouts: dict; texts: list; goal: str; step: int
    frame: object = None; unreached: tuple = None; asked: set = field(default_factory=set); unread: list = field(default_factory=list)
    objectives: list = field(default_factory=list)  # the reviewer's live instruction leads (the card reads them)
    reread: list = field(default_factory=list); fruitless: set = field(default_factory=set)  # (step, text) read again; unknown-glyph sets a read_text call taught nothing about
    text_at: int = 0  # the decision the last text was read
    confirms: dict = field(default_factory=dict)  # layout -> Counter of the confirm that changed a text-entry screen (START | last), the one tried first next time
    text_places: list = field(default_factory=list)  # (text, area, cell, facing) of every new text read
    order: object = None  # the standing order: a chosen destination carried on across decisions (card.Order)
    records: object = None  # player.records.Records: the linked memory the card and the reviewer read
    typed: set = field(default_factory=set)  # the names the player typed into a text field (letters): never a lead target
    watch: object = None; readings: list = field(default_factory=list); status: str = ""  # the named readouts of the layout, and what they read on this frame
    eyes: object = None  # player.eyes.Eyes: the learned walkable chance that ranks untested cells and costs unknown ground
    refused: dict = field(default_factory=dict)  # (option key, area) -> {"said", "where"}: where the game stopped this option and why (A4)
    said: list = field(default_factory=list); said_tail: bool = False  # the conversations read, one stitched record each; whether the last box was left up
    quests: bool = False; refused_now: bool = False  # quests on: the card's one directive source; the last carry_out was refused by the game
    name: str = ""  # who the player is: typed at name entry or given at start (memory/self.json)
    goal_key: str = ""  # the card key of what the focus quest points at (the option it tags)


def runs_dir(): return Path(os.getenv("AVATAR_RUNS", "runs"))


SELF = "self.json"


def read_name(mem):
    """(name, from) from memory/self.json, else ('', ''). Loaded on start and on resume."""
    try: data = json.loads((Path(mem) / SELF).read_text(encoding="utf-8"))
    except (OSError, ValueError): return "", ""
    name = data.get("name") if isinstance(data, dict) else None
    return (str(name), str(data.get("from") or "")) if isinstance(name, str) and name.strip() else ("", "")


def write_name(mem, name, source):
    """`{"name": str, "from": "typed" | "start"}`: who the player is, kept across decisions and resumes."""
    mem = Path(mem); mem.mkdir(parents=True, exist_ok=True)
    (mem / SELF).write_text(json.dumps({"name": name, "from": source}, ensure_ascii=False), encoding="utf-8")


def named(s, name):
    """Give the player its name: it goes in the packet and on the card, and its words are never a lead target."""
    s.name = name
    if name: s.typed |= {x for x in re.split(r"\W+", name.upper()) if len(x) >= 3}


def seed_stores(folder, root=None):
    """Copy the v2 looks store (with its crops), the letter table and the eyes net (with its labels) into a run folder, so a run never writes the shared files."""
    folder, root = Path(folder), Path(root or runs_dir())
    folder.mkdir(parents=True, exist_ok=True); (folder / "memory").mkdir(exist_ok=True)
    for src, dst in ((root / "eyes" / "walkable.pt", "eyes.pt"), (root / "eyes" / "walkable.npz", "eyes.npz")):
        if src.exists() and not (folder / "memory" / dst).exists(): shutil.copy2(src, folder / "memory" / dst)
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


MODEL_MB = 4900  # measured 2026-11-12 (5983 MB warm vs 1095 MB unloaded); re-measure if the model or context changes


def gpu_used_mb(model=MODEL):
    """GPU memory in use, not counting our own model kept warm by Ollama (reused by every run, so not 'busy')."""
    out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30).stdout
    used = max((int(x) for x in out.split()), default=0)
    try: loaded = subprocess.run(["ollama", "ps"], capture_output=True, text=True, timeout=30).stdout.splitlines()[1:]
    except (OSError, subprocess.SubprocessError): loaded = []
    names = [line.split()[0] for line in loaded if line.strip()]
    return max(0, used - MODEL_MB) if names == [model] else used


def _observe(s):
    settle = wait_settled(s.env)
    s.frame, s.view = settle.frame, s.senses.view(settle.frame)
    if s.view.area_cut: s.map.moved("A", "cut", s.view, s.step, frame=s.frame)
    elif s.view.layout == "open": s.map.see(s.view, s.step, frame=s.frame)


def _crops(s):
    """Keep the picture of every look on screen, so a partly covered or shifted look can still be matched to a known one (LookTable.near)."""
    have = s.looks._load_crops()
    for r, row in enumerate(s.view.cells):
        for c, l in enumerate(row):
            if l not in have: s.looks._crop(l, s.frame.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)))


def _teach(s, model):
    """The teacher's turn after a wake: the blanks of an unreadable text line are filled in from its text alone (a letter needs two agreeing votes from two different lines);
    a line with as many unknown glyphs as known characters goes out as an image to read_text."""
    if not s.unread: return
    frame, glyphs, miss = s.unread[-1]; s.unread.clear()
    fill, hard = s.letters.blanks(glyphs)
    for line, unknown in fill:
        if all(line in s.letters.lines[g] for g in unknown): continue  # this very line already voted
        said = {}
        for g, c in zip(unknown, teacher.fill_blank(model, line, len(unknown))): said.setdefault(g, set()).add(c)
        for g, cs in said.items():
            c = next(iter(cs))
            if len(cs) == 1 and c not in CURSORS and (len(c) == 1 or c in TOKENS): s.letters.vote(g, c, source="guess", step=s.step, line=line)
    if hard and miss not in s.fruitless:  # the same unknown glyphs already taught nothing: do not ask again
        known, said = len(s.letters.confident()), teacher.read_text(model, frame)
        if said: s.letters.learn(glyphs, said, step=s.step, source="guess")
        if len(s.letters.confident()) <= known: s.fruitless.add(miss)


def _caption(s, model):
    """One teacher call per area with enough open-layout cells, kept as a guess on the area ('' when unanswered, so never asked twice)."""
    area = s.map.areas.get(s.map.area)
    if area and area.caption is None and len(area.cells) >= CAPTION_CELLS: area.caption = teacher.caption(model, s.frame)


def _order(s, option, wake, order):
    """The standing order after one decision: a destination option makes it (or renews it) unless the wake ends it; a menu pick or a repeat leaves it paused; anything else drops it."""
    if option.kind in card.DEST:
        ends = wake.kind in ORDER_ENDS or (wake.kind == "new_text" and health(s.readings, "enemy") is None)
        return None if ends else order if order and order.option is option else card.Order(option, s.step)
    return s.order if option.kind in ("pick", "repeat") else None


STEP_BACK = 12  # decisions with nothing new before the reviewer is asked to step back (and every STEP_BACK after)


def _snap(s, rv):
    """What memory holds now, to tell what a decision added."""
    return {"cells": sum(len(a.cells) for a in s.map.areas.values()), "areas": set(s.map.areas), "texts": len(s.texts), "closed": sum(l["status"] == "closed" and not l.get("evidence", {}).get("again") for l in rv.leads), "again": sum(bool(l.get("evidence", {}).get("again")) for l in rv.leads),
            "readings": sorted(f"{r.owner} {r.label} {r.value}" for r in s.readings if r.kind in ("bar", "number")),
            "named": sum(len(r.names) for r in rv.records.recs.values()), "said": sum(l["relation"] == "said" for l in rv.records.links.values())}


TEXT_NEAR = .7  # difflib ratio of the letters; a garbled re-read of a box heard before scores above it, a different box below. Tune on a corpus if it misfires.


def _near(l, heard): return any(l in h or h in l or difflib.SequenceMatcher(None, l, h).ratio() >= TEXT_NEAR for h in heard if isinstance(h, str))


def _cells(a, b): return max(0, b["cells"] - a["cells"])  # ground explored: counted beside the story, never as it


def _new(a, b, s, heard):
    """The story `b` holds that `a` did not, and only what is reliable: an area, a text unlike any heard (a garbled re-read is a match), a bar or number readout state not seen before, a lead closed,
    a name given to a record, a said link. New cells and records or links born from sight are ground, not story (`_cells`). On a menu screen only an area is story."""
    out = [f"area {x}" for x in sorted(b["areas"] - a["areas"])]
    menu = card.kind(s) == "menu"
    for t in [] if menu else s.texts[a["texts"]:b["texts"]]:
        l = _letters(t)
        if not _garbled(t) and l and not _near(l, heard): heard.add(l); out.append(f"text '{' '.join(t.split())[:40]}'")
    r = tuple(b["readings"]); fresh = not menu and r != tuple(a["readings"]) and ("readout", r) not in heard; heard.add(("readout", r))
    return out + (["readout changed"] if fresh else []) + (["lead closed"] if b["closed"] > a["closed"] else []) + (["name given"] if b.get("named", 0) > a.get("named", 0) else []) + (["said link"] if b.get("said", 0) > a.get("said", 0) else [])


def play(env, model, folder, *, goal, decisions, on_decision=None, progress="", atlas=None, quests=False, name=""):
    """`atlas`: an atlas folder (player.atlas.rebuild); its records load as guesses. `progress` prefixes the per-decision progress line on stderr (the bench and ladder put their episode or seed there).
    `name`: who the player is, given at start (bench states start after naming); without it the name typed at name entry is loaded from memory/self.json."""
    folder = Path(folder); mem = folder / "memory"; (folder / "frames").mkdir(parents=True, exist_ok=True); mem.mkdir(exist_ok=True)
    looks = LookTable(folder / "looks.jsonl", folder.name); rv = Reviewer(folder, folder.name); wrote = 0
    rv.records = Records(mem, looks, atlas and Path(atlas) / "records.json")
    eye = eyemod.Eyes(folder)
    s = Sensed(env, Senses(), None, Map(mem, looks, eye), looks, Letters(folder / "letters.jsonl"), Journal(mem / "journal.jsonl"), {}, [], goal, 0, watch=Watchers(folder, folder.name), records=rv.records, eyes=eye)
    q = Quests(mem, goal=goal) if quests else None  # the quest log and its two calls; None: the old goal and lead paths, unchanged
    s.quests = bool(q)
    if name: write_name(mem, name, "start")
    named(s, name or read_name(mem)[0])
    last_area, dead_run = None, 0
    env.listen(s.senses.listen); s.senses.listen(env.screenshot(), 0)
    press, pressed = env.press, []
    def logged(key, *a, **k): pressed.append(key); return press(key, *a, **k)
    env.press = logged
    out, nones, stop = {"decisions": 0, "stop": "decisions", "name": ""}, 0, None
    heard, late, last = set(), None, None  # texts read before (letters only); late: (journal entry, snapshot at its end) still waiting for the observation its action led to
    try:
        for n in range(1, decisions + 1):
            s.step, model.step, calls, pressed[:] = n, n, getattr(model, "seq", 0), []
            s.refused_now = False
            seen = (sum(len(a.cells) for a in s.map.areas.values()), len(s.texts))
            _observe(s)
            s.watch.see(s, model)  # the first sight of a layout (its kind, a guess) and its readouts named: one call; later frames are read by code
            if act.settle_text(env, s): _observe(s); s.watch.see(s, model)
            if len(s.texts) > seen[1]: s.text_at = n
            if s.view.layout == "open" and not s.map.boxed: _crops(s); _caption(s, model)
            rv.records.see(s, model)
            now = _snap(s, rv)
            if last and (now["closed"] > last["closed"] or now["readings"] != last["readings"]): s.map.epoch += 1  # the world may have changed: turned-back edges are testable again
            last = now
            if late: s.journal.credit(late[0], _new(late[1], now, s, heard), _cells(late[1], now), "read again, nothing new" if now.get("again", 0) > late[1].get("again", 0) else "")  # the screen the last decision led to is part of what it gave
            stuck = bool(q and s.journal.dry() and s.journal.dry() % STEP_BACK == 0 and card.untested(s))
            if not q and s.journal.dry() and s.journal.dry() % STEP_BACK == 0 and (items := card.untested(s)): rv.stepback(model, s, items)
            order = s.order if s.order and s.order.n < ORDER_CAP and card.kind(s) == "world" else None  # a standing order goes on without asking the decider
            opts = [] if order else card.options(s); text = "" if order else card.card(s, opts)
            s.frame.save(folder / "frames" / f"{n:06d}.png")
            fought = health(s.readings, "enemy") is not None  # a battle is on screen or was fought in this decision: its text is not a lead
            pick = next((o.n for o in opts if o.kind == "cell"), None)  # the gridded picture goes out only on a decision that offers the grid option
            d = None if order else decide.decide(model, text, len(opts), [card.grid(s.frame)] if pick else (), pick)
            row = {"step": n, "screen": card.kind(s), "place": (s.map.area and s.map.region()) or s.map.area, "tile": list(s.map.pos), "frame": f"frames/{n:06d}.png"}
            late = None; wake = None
            if d is None and not order:
                nones += 1; entry = s.journal.open(n, "no valid reply", "")
                s.journal.close(entry, wake="no_progress", effects=["no_change"], outcome="no valid reply")
                row.update(choice={"verb": "none", "target": None, "why": "", "text": "no valid reply"}, outcome={"effects": [], "wake": "no_valid_reply"})
                if nones >= NONES: stop = "3 invalid replies in a row"
            else:
                nones, option = 0, order.option if order else opts[d.do - 1]
                note = "continue" if order else d.note
                entry = s.journal.open(n, ("continue: " if order else "") + option.text, note)
                target, key, before, area0 = card.target(option, s), card.okey(option.kind, option.target, s), card.screen(s), s.map.area
                rv.use(option, n)
                shown = s.frame
                wake = act.carry_out(env, s, option, d.keys or (["A"] if option.kind == "buttons" else []) if d else [], d.cell if d else None)
                fought |= wake.kind == "battle_end"
                end = _snap(s, rv); late = (entry, end)
                s.journal.close(entry, wake=wake.kind, effects=wake.effects, outcome=wake.detail, key=key, cont=bool(order), info=wake.typed, new=_new(now, end, s, heard), cells=_cells(now, end), idle=before is not None and card.screen(s) == before, nochange=wake.effects == ["no_change"] and card.kind(s) == "world", still=ImageChops.difference(shown.convert("RGB"), s.frame.convert("RGB")).getbbox() is None, keys=list(wake.presses)[:12])
                if wake.typed and (m := re.search(r'now "([^"]*)"', wake.typed)):
                    s.typed |= {x for x in re.split(r"\W+", m.group(1).upper()) if len(x) >= 3}
                    if typed_name := " ".join(m.group(1).split()): write_name(mem, typed_name, "typed"); named(s, typed_name)  # the name entry: the last value before it closed
                if len(s.texts) > seen[1]: s.text_at = n
                act.save_said(s)
                _teach(s, model)
                if order: order.n += 1
                s.order = _order(s, option, wake, order or s.order)
                row.update(choice={"verb": "continue" if order else option.kind, "target": target, "why": note, "text": option.text}, outcome={"effects": wake.effects, "wake": wake.kind})
            rv.records.hear(s); rv.step(model, s, fought)
            then = act.then(s, wake, area0) if d or order else "moved on"  # the outcome of the option this decision carried out
            for rec in s.said:
                if rec.get("at") == n and not rec.get("then"): rec["then"] = then
            if s.said: act.save_said(s)
            # the one event this decision leaves behind, with the options it was chosen from: written even with quests off (Part C cuts its cases from it)
            fresh = [r for r in s.said if r.get("at") == n]
            arrived = s.map.area if last_area and s.map.area and s.map.area != last_area else None
            dead_run = dead_run + 1 if (wake and wake.kind == "blocked" and wake.typed == "nothing moved") else 0
            new = bool(fresh or arrived or s.refused_now or dead_run >= 2 or stuck)
            ev = {"step": n, "said": fresh, "did": row["choice"]["text"], "then": then, "arrived": arrived,
                  "refused": [row["choice"]["text"]] if s.refused_now else [], "dead": dead_run, "stuck": bool(stuck),
                  "area": s.map.area, "pos": list(s.map.pos)}
            if new:
                with (mem / "events.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"step": n, "run": folder.name, "event": ev, "options": [{"n": o.n, "text": o.text, "kind": o.kind} for o in opts],
                                        "journal": s.journal.lines(6), "places": {a.id: a.name or a.caption for a in s.map.areas.values() if a.name or a.caption}},
                                       ensure_ascii=False) + "\n")
            last_area = s.map.area
            if q and not order and new: q.step(model, s, ev, opts)  # this decision's event, asked now: the next card is built from the answer, and no quest call picks an option
            if q: s.story, s.quest_line, s.goal_key = q.focus_line(), q.others_line(), q.goal_key()
            row.update(calls=getattr(model, "seq", 0) - calls, ms=round(d.ms) if d else 0)
            with (folder / "trace.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
            with (folder / "presses.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": n, "keys": list(pressed)}) + "\n")
            (mem / "notebook.json").write_text(json.dumps({"quests": rv.quests(), "focus": row["choice"]["text"], "notes": s.journal.lines(6)}, ensure_ascii=False), encoding="utf-8")
            with (mem / "texts.jsonl").open("a", encoding="utf-8") as f: f.writelines(json.dumps({"step": n, "text": x}, ensure_ascii=False) + "\n" for x in s.texts[wrote:])
            wrote = len(s.texts); s.map.save(); rv.records.save()
            s.eyes.relearn(n)  # every 300 new labels, between two decisions
            out["decisions"] = n
            print(f"progress {progress}decision {n}/{decisions} ({100 * n // decisions}%)", file=sys.stderr, flush=True)
            if stop: out["stop"] = stop; break
            if on_decision and on_decision(n, row): out["stop"] = "stopped by on_decision"; break
    finally:
        env.press = press
    out["name"] = s.name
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


def main(argv=None, on_decision=None):
    """on_decision(env, folder, n, row), if given, runs after every decision and may return True to stop."""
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
        result = play(env, model, folder, goal=a.goal, decisions=a.decisions, on_decision=on_decision and (lambda n, row: on_decision(env, folder, n, row)))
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
