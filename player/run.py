"""The runner: observe, decide, act, journal, one decision at a time, writing the files the live viewer reads.
  python -m player.run --state PATH | --boot --run NAME [--decisions N] [--model TAG] [--live] [--goal TEXT] [--game NAME] [--steer TEXT ...]
  python -m player.run --window TITLE [--boot] [--keys A=x,B=z] [--crop X,Y,W,H] [--input post|focus] [--mute] --run NAME   (a game in a desktop window, Windows)"""
import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageChops

from agent.env_pyboy import PyBoyEnv, find_rom
from agent.env_window import WindowEnv, parse_crop, parse_keys
from agent.model import open_client, provider_of
from agent.observer import wait_settled
from player.history import History, fingerprint
from player import act, card, decide, eyes as eyemod, teacher
from player.journal import Journal
from player.letters import CURSORS, TOKENS, Letters
from player.looks import LookTable
from player.map import Map
from player.menus import Menus
from player.records import Records
from player.senses import Senses
from player.signs import heading
from player.things import Things
from player.watch import Watchers

MODEL, GPU_LIMIT_MB, NONES = "gemma4:e4b-it-q4_K_M", 2048, 3  # NONES: invalid replies in a row that end the run


@dataclass
class Sensed:
    env: object; senses: object; view: object; map: object; looks: object; letters: object; journal: object
    layouts: dict; texts: list; goal: str; step: int
    frame: object = None; unreached: tuple = None; asked: set = field(default_factory=set); unread: list = field(default_factory=list)
    reread: list = field(default_factory=list); fruitless: set = field(default_factory=set)  # (step, text) read again; unknown-glyph sets a read_text call taught nothing about
    text_at: int = 0  # the decision the last text was read
    confirms: dict = field(default_factory=dict)  # layout -> Counter of the confirm that changed a text-entry screen (START | last), the one tried first next time
    text_places: list = field(default_factory=list)  # (text, area, cell, facing) of every new text read
    records: object = None  # player.records.Records: the linked memory the card reads
    typed: set = field(default_factory=set)  # the names the player typed into a text field (letters): never a lead target
    watch: object = None; readings: list = field(default_factory=list); status: str = ""  # the named readouts of the layout, and what they read on this frame
    eyes: object = None  # player.eyes.Eyes: the learned walkable chance that ranks untested cells and costs unknown ground
    refused: dict = field(default_factory=dict)  # (option key, area) -> {"said", "where"}: where the game stopped this option and why (A4)
    said: list = field(default_factory=list); said_tail: bool = False  # the conversations read, one stitched record each; whether the last box was left up
    refused_now: bool = False  # the last carry_out was refused by the game
    name: str = ""  # who the player is: typed at name entry or given at start (memory/self.json)
    own_goal: tuple = None  # (the actor's own goal, the decision it set it)
    steer: list = field(default_factory=list)  # the user's instructions: given at start (--steer) and read again from <run>/steer.txt every decision; the actor must follow them
    history: object = None  # player.history.History: the state each decision started from and what it did
    lead: dict = None  # the lead explore works on: {place, side, since}, kept until it has nothing untried left (the state shows it)
    menus: object = None  # player.menus.Menus: what each press did, learned passively and logged (menus.jsonl), not shown in the state


def runs_dir(): return Path(os.getenv("AVATAR_RUNS", "runs"))


SELF = "self.json"
STEER = "steer.txt"  # the user's live instructions, one per line, in the run folder
INSTRUCTION = "instruction.txt"  # the user's briefing, read once at start (--instructions copies it here)
GIVEN = re.compile(r"\byour name is ([A-Z][A-Z0-9.]{1,9})!")  # the game saying the player's name, in its own capitals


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
    """A model client (Ollama or a hosted API, by tag) whose calls land in <folder>/calls.jsonl with the decision step (the viewer's footer and per-step call list)."""
    folder = Path(folder); folder.mkdir(parents=True, exist_ok=True)
    def log(row):
        with (folder / "calls.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({**row, "step": getattr(model, "step", 0)}, default=str) + "\n")
    model = open_client(tag, log=log, image_dir=folder / "images")
    return model


MODEL_MB = 4900  # measured 2026-11-12 (5983 MB warm vs 1095 MB unloaded); re-measure if the model or context changes


def gpu_used_mb(model=MODEL):
    """GPU memory in use, not counting our own model kept warm by Ollama (reused by every run, so not 'busy')."""
    # no nvidia-smi (a Docker container sees no GPU) reads as 0, so the guard is off there; pass the GPU through if it matters
    try: out = subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError): return 0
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


def _notice(s, model, n=6):
    """The vision pass over the things of this place: up to `n` looks are shown to the model in a close-up, each from at most things.ASKS places ever (Things is shared between runs)."""
    if s.view.layout != "open" or not s.map.area or s.map.boxed or not (card.walked(s.map)[0] or s.map._here().carried): return
    for at, look in s.map.to_name()[:n]:
        view = s.map.close_up(at); s.map.asked_at.add((s.map.area, at)); ident = s.map.known.view(view)
        if ident in s.map.known.rows.get(look, {}).get("views", ()): continue  # an earlier run asked about this very place
        flat = len(set(view.crop((32, 32, 48, 48)).getdata())) == 1  # one flat colour is no thing
        s.map.known.name(look, "ground or path" if flat else teacher.name_thing(model, view) or "other", ident)


def _names(s, model):
    """The names in each text a fixed thing showed since the last decision: a sign that names where it stands names that part of the map (Map.signed)."""
    for area, cell, text in s.map.unnamed: s.map.signed(area, cell, *heading(text, teacher.names_in(model, text)), text)
    s.map.unnamed.clear()


def _teach(s, model):
    """The teacher's turn after a wake: the blanks of an unreadable text line are filled in from its text alone (a letter needs two agreeing votes from two different lines);
    a line with as many unknown glyphs as known characters goes out as an image to read_text."""
    if not s.unread: return
    frame, glyphs, miss = s.unread[-1]; s.unread.clear()
    fill, hard = s.letters.blanks(glyphs)
    for line, unknown in fill:
        lone = re.search(r"\S {3,}(_+)$", line)  # blanks far behind the last word are no letters: the arrow that waits for a press was learned as an "a", and every text with it looked new
        if lone: line, unknown = line[:lone.start(1)].rstrip(), unknown[:len(unknown) - len(lone[1])]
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


def _snap(s):
    """What memory holds now, to tell what a decision added."""
    return {"cells": sum(len(a.cells) for a in s.map.areas.values()), "areas": set(s.map.areas), "texts": len(s.texts),
            "readings": sorted(f"{r.owner} {r.label} {r.value}" for r in s.readings if r.kind in ("bar", "number")),
            "named": sum(len(r.names) for r in s.records.recs.values()), "said": sum(l["relation"] == "said" for l in s.records.links.values())}


def _letters(t): return "".join(c for c in str(t).lower() if c.isalpha())
def _garbled(t): return t.count("?") > 0.4 * max(len(t), 1)  # text the letter table could not read


TEXT_NEAR = .7  # difflib ratio of the letters; a garbled re-read of a box heard before scores above it, a different box below. Tune on a corpus if it misfires.


def _near(l, heard): return any(l in h or h in l or difflib.SequenceMatcher(None, l, h).ratio() >= TEXT_NEAR for h in heard if isinstance(h, str))


def _moved(a, b):
    """A readout shown on both screens whose value differs: a bar that moved. One shown on only one of them is a screen change (a move menu covering a bar), not a round."""
    split = lambda rs: {" ".join(x.split()[:2]): " ".join(x.split()[2:]) for x in rs}
    old, new = split(a), split(b)
    return any(k in old and old[k] != v for k, v in new.items())


def _cells(a, b): return max(0, b["cells"] - a["cells"])  # ground explored: counted beside the story, never as it


def _new(a, b, s, heard):
    """The story `b` holds that `a` did not, and only what is reliable: an area, a text unlike any heard (a garbled re-read is a match), a bar or number readout state not seen before,
    a name given to a record, a said link. New cells and records or links born from sight are ground, not story (`_cells`). On a menu screen only an area is story."""
    out = [f"area {x}" for x in sorted(b["areas"] - a["areas"])]
    battle = getattr(s, "battle", False)  # measured: the teacher's label and two health bars drawn alike
    menu = card.kind(s) == "menu" and not battle  # a fight is worked on a menu, and its texts and bars are the fight moving
    for t in [] if menu else s.texts[a["texts"]:b["texts"]]:
        l = _letters(t)
        if not _garbled(t) and l and not _near(l, heard): heard.add(l); out.append(f"text '{' '.join(t.split())[:40]}'")
    r = tuple(b["readings"])
    if battle: fresh = _moved(a["readings"], b["readings"])  # in a fight a bar that moved is a round played, even to a value seen before
    else: fresh = not menu and r != tuple(a["readings"]) and ("readout", r) not in heard
    heard.add(("readout", r))
    return out + (["readout changed"] if fresh else []) + (["name given"] if b.get("named", 0) > a.get("named", 0) else []) + (["said link"] if b.get("said", 0) > a.get("said", 0) else [])


def steering(folder, given=()):
    """The user's instructions: those given at start, then each non-empty line of <run>/steer.txt (read every decision, so a running agent can be steered)."""
    path = Path(folder) / STEER
    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    return [*given, *(l for l in lines if l and not l.startswith("#"))]


def play(env, model, folder, *, goal, decisions, on_decision=None, progress="", name="", game="", boot=False, steer=(), brief="", learned=None, things=None):
    """One brain: each decision the model gets the plain screen and the measured state (card.state) and replies with a list of actions (decide.act_list), run in order by act.run_actions.
    `progress` prefixes the per-decision progress line on stderr. `name`: who the player is, given at start; without it the name typed at name entry is loaded from memory/self.json.
    `boot`: the game started from power-on, so the first field typed is the player's own name; a run started mid-game may first type a nickname, and learns the name only from the game.
    `learned`: the shared file of learned menu ways (menus.Menus), read at start and saved every 10 decisions and at the end; `things`: the same for what each look turned out to be (things.Things)."""
    folder = Path(folder); mem = folder / "memory"; (folder / "frames").mkdir(parents=True, exist_ok=True); mem.mkdir(exist_ok=True)
    looks = LookTable(folder / "looks.jsonl", folder.name); records = Records(mem, looks); wrote = 0
    eye = eyemod.Eyes(folder)
    s = Sensed(env, Senses(), None, Map(mem, looks, eye), looks, Letters(folder / "letters.jsonl"), Journal(mem / "journal.jsonl"), {}, [], goal, 0, watch=Watchers(folder, folder.name), records=records, eyes=eye, history=History(), menus=Menus(folder / "menus.jsonl", learned))
    s.map.known = Things(things)
    if name: write_name(mem, name, "start")
    named(s, name or read_name(mem)[0])
    env.listen(s.senses.listen); s.senses.listen(env.screenshot(), 0)
    publisher = None
    if isinstance(env, (PyBoyEnv, WindowEnv)):  # headless and window runs feed the viewer's live frame too (--live hosts publish their own)
        from scripts.watch_run import FramePublisher
        from agent.env_pyboy import FrameSnapshot
        publisher, gen = FramePublisher(folder), str(time.monotonic())
        feed = lambda image, seq: publisher.publish(FrameSnapshot(gen, seq, time.monotonic(), image))
        env.watch(feed) if isinstance(env, WindowEnv) else env.listen(feed)  # a window plays on between presses, so it is watched, not ticked
    press, pressed = env.press, []
    def logged(key, *a, **k): pressed.append(key); return press(key, *a, **k)
    env.press = logged
    out, nones, stop = {"decisions": 0, "stop": "decisions", "name": ""}, 0, None
    heard, late, last, since = set(), None, None, {}  # texts read before (letters only); late: (journal entry, snapshot at its end) still waiting for the observation its action led to
    try:
        for n in range(1, decisions + 1):
            s.step, model.step, calls, pressed[:] = n, n, getattr(model, "seq", 0), []
            s.refused_now = False
            seen = (sum(len(a.cells) for a in s.map.areas.values()), len(s.texts))
            _observe(s)
            s.watch.see(s, model)  # the first sight of a layout (its kind, a guess) and its readouts named: one call; later frames are read by code
            if act.settle_text(env, s): _observe(s); s.watch.see(s, model)
            if len(s.texts) > seen[1]: s.text_at = n
            if s.view.layout == "open" and not s.map.boxed: _crops(s)
            records.see(s); _notice(s, model); _names(s, model)
            now = _snap(s)
            if last and now["readings"] != last["readings"]: s.map.epoch += 1  # the world may have changed: turned-back edges are testable again
            last = now
            if late: s.journal.credit(late[0], _new(late[1], now, s, heard), _cells(late[1], now))  # the screen the last decision led to is part of what it gave
            s.steer = steering(folder, steer)
            for t in s.steer: since.setdefault(t, n)  # when each instruction first showed: one added while running is marked new
            s.steer_since = since
            s.history.see(n, *fingerprint(s, card.kind(s)))
            text = card.state(s)
            s.frame.save(folder / "frames" / f"{n:06d}.png")
            d = decide.act_list(model, text, [s.frame.convert("RGB").resize((s.frame.width * 3, s.frame.height * 3), Image.NEAREST)], game=game, brief=brief, **card.offer(s))  # the plain screen with the measured state, and what can be done on it
            if d is not None and not d.actions: d = None  # an empty list is no reply
            if d is not None and d.goal: s.own_goal = (d.goal, n)
            if d is not None and d.place_name and s.map.area in s.map.areas: s.map.areas[s.map.area].label = d.place_name
            row = {"step": n, "screen": card.kind(s), "place": (s.map.area and s.map.region()) or s.map.area, "tile": list(s.map.pos), "frame": f"frames/{n:06d}.png"}
            late = None; wake = None; actions = []
            note = d.note if d else ""

            def unit(text, key, run):
                """One action, journalled: its entry opens before `run` and closes with what it changed. The next observation is credited to the last one."""
                nonlocal now, late
                entry = s.journal.open(n, text, note)
                before, shown = card.screen(s), s.frame
                wake = run()
                end = _snap(s); late = (entry, end)
                s.journal.close(entry, wake=wake.kind, effects=wake.effects, outcome=wake.detail, key=key, info=wake.typed, new=_new(now, end, s, heard), cells=_cells(now, end),
                                idle=before is not None and card.screen(s) == before, nochange=wake.effects == ["no_change"] and card.kind(s) == "world", still=ImageChops.difference(shown.convert("RGB"), s.frame.convert("RGB")).getbbox() is None,
                                keys=list(wake.presses)[:12], at=wake.where or act.here(s), game=wake.game)
                now = end
                return wake
            if d is None:
                nones += 1; entry = s.journal.open(n, "no valid reply", "")
                s.journal.close(entry, wake="no_progress", effects=["no_change"], outcome="no valid reply")
                row.update(choice={"verb": "none", "target": None, "why": "", "text": "no valid reply"}, outcome={"effects": [], "wake": "no_valid_reply"})
                if nones >= NONES: stop = "3 invalid replies in a row"
            else:
                nones, area0 = 0, s.map.area
                res = act.run_actions(env, s, d.actions, unit)  # each action is journalled by unit as it runs; the list stops where the situation changed
                wake = res[-1][1] or act.Wake("skipped", ["no_change"], [], res[-1][2])
                s.history.done(t for t, _, _ in res)
                actions = [{"do": a["do"], "args": {x: v for x, v in a.items() if x != "do"}, "wake": w.kind if w else "skipped", **({"game": w.game} if w and w.game else {})} for a, (_, w, _) in zip(d.actions, res)]
                if wake.typed and (m := re.search(r'now "([^"]*)"', wake.typed)):
                    s.typed |= {x for x in re.split(r"\W+", m.group(1).upper()) if len(x) >= 3}
                    if (typed_name := " ".join(m.group(1).split())) and not s.name and boot: write_name(mem, typed_name, "typed"); named(s, typed_name)  # the first name entry only: a later field (a nickname) is not the player's name
                if len(s.texts) > seen[1]: s.text_at = n
                for t in s.texts[seen[1]:]:  # the game naming the player ("So your name is RED!") is as good as the name typed
                    if (m := GIVEN.search(" ".join(t.split()))) and m.group(1) != getattr(s, "name", ""): write_name(mem, m.group(1), "game"); named(s, m.group(1))
                act.save_said(s)
                _teach(s, model)
                row.update(choice={"verb": d.actions[0]["do"], "target": None, "why": note, "text": "; ".join(t for t, _, _ in res)}, outcome={"effects": wake.effects, "wake": wake.kind}, actions=actions)
            records.hear(s)
            then = act.then(s, wake, area0) if d else "moved on"  # the outcome of the list this decision carried out
            for rec in s.said:
                if rec.get("at") == n and not rec.get("then"): rec["then"] = then
            if s.said: act.save_said(s)
            row.update(calls=getattr(model, "seq", 0) - calls, ms=round(d.ms) if d else 0)
            with (folder / "trace.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
            with (folder / "presses.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": n, "keys": list(pressed)}) + "\n")
            (mem / "notebook.json").write_text(json.dumps({"goal": s.own_goal[0] if s.own_goal else s.goal, "focus": row["choice"]["text"], "notes": s.journal.lines(6)}, ensure_ascii=False), encoding="utf-8")
            with (mem / "texts.jsonl").open("a", encoding="utf-8") as f: f.writelines(json.dumps({"step": n, "text": x}, ensure_ascii=False) + "\n" for x in s.texts[wrote:])
            wrote = len(s.texts); s.map.save(); records.save()
            s.eyes.relearn(n)  # every 300 new labels, between two decisions
            out["decisions"] = n
            if n % 10 == 0: s.menus.save(); s.map.known.save()
            print(f"progress {progress}decision {n}/{decisions} ({100 * n // decisions}%)", file=sys.stderr, flush=True)
            if stop: out["stop"] = stop; break
            if on_decision and on_decision(n, row): out["stop"] = "stopped by on_decision"; break
    finally:
        env.press = press
        s.menus.save(); s.map.known.save()
        if publisher: publisher.close()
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
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--state", type=Path); where.add_argument("--boot", action="store_true")
    ap.add_argument("--window", help="play the game in the desktop window whose title contains this text, instead of a ROM in PyBoy")
    ap.add_argument("--keys", default="", type=parse_keys, help="with --window: the window's key for each pad button, e.g. A=x,B=z,START=enter (default: mGBA's map)")
    ap.add_argument("--input", choices=("post", "focus"), default="post", help="with --window: post keys to the window in the background (default), or type them as a real keyboard into the focused window, for games that ignore posted keys")
    ap.add_argument("--mute", action="store_true", help="with --window: mute the game's sound while the agent plays (restored at the end)")
    ap.add_argument("--crop", type=parse_crop, help="with --window: the game screen inside the window's client area, x,y,w,h in pixels (default: the whole client area)")
    ap.add_argument("--run", required=True); ap.add_argument("--decisions", type=int, default=100)
    ap.add_argument("--model", default=MODEL); ap.add_argument("--live", action="store_true")
    ap.add_argument("--goal", default="Make progress in the game.")
    ap.add_argument("--steer", action="append", default=[], help="an instruction the agent must follow (repeatable); more can be added while it runs, one per line, in <run>/steer.txt")
    ap.add_argument("--instructions", type=Path, help="a text file briefing the agent for the whole run (what you want, facts, what each control does); copied to <run>/instruction.txt, in the system prompt")
    ap.add_argument("--game", default="", help="the game's name; the model is told it and may use what it knows about the game")
    a = ap.parse_args(argv)
    if a.window and (a.state or a.live): ap.error("--window plays the window as it is: no --state or --live")
    if not (a.window or a.state or a.boot): ap.error("one of --state, --boot or --window is required")
    used = 0 if provider_of(a.model) else gpu_used_mb()  # a hosted API needs no local GPU
    if used > GPU_LIMIT_MB:
        print(f"refusing to start: {used} MB of GPU memory is already in use (limit {GPU_LIMIT_MB} MB); another model session may be running", file=sys.stderr)
        return 2
    folder = runs_dir() / a.run
    learned = runs_dir() / "menus" / f"{'_'.join(re.findall(r'[a-z0-9]+', a.game.lower())) or 'game'}.json"  # the menu ways learned for this game, shared by its runs
    if a.boot and folder.exists(): shutil.rmtree(folder)  # a fresh game starts with empty memory: no journal, map, notes or name from an earlier run of this name
    seed_stores(folder)
    if a.instructions: shutil.copy2(a.instructions, folder / INSTRUCTION)
    brief = (folder / INSTRUCTION).read_text(encoding="utf-8") if (folder / INSTRUCTION).exists() else ""  # a resumed run keeps its briefing
    model, state = open_model(a.model, folder), str(a.state) if a.state else None
    def work(env):
        if a.boot: _boot(env)
        result = play(env, model, folder, goal=a.goal, decisions=a.decisions, game=a.game, boot=a.boot, steer=a.steer, brief=brief, learned=learned, things=learned.parent.parent / "things" / learned.name, on_decision=on_decision and (lambda n, row: on_decision(env, folder, n, row)))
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
        env = WindowEnv(a.window, keys=a.keys, crop=a.crop, input=a.input, mute=a.mute) if a.window else PyBoyEnv(find_rom(), state=state)
        try: work(env)
        finally: env.close()
    return 0


if __name__ == "__main__": raise SystemExit(main())
