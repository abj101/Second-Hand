"""The runner: observe, decide, act, journal, one decision at a time, writing the files the live viewer reads.
  python -m player.run --state PATH | --boot --run NAME [--decisions N] [--model TAG] [--live] [--goal TEXT]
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
from dataclasses import dataclass, field, replace
from pathlib import Path

from PIL import Image, ImageChops

from agent.env_pyboy import PyBoyEnv, find_rom
from agent.env_window import WindowEnv, parse_crop, parse_keys
from agent.model import open_client, provider_of
from agent.observer import wait_settled
from player import act, card, decide, eyes as eyemod, notes, teacher
from player.journal import Journal
from player.letters import CURSORS, TOKENS, Letters
from player.looks import LookTable
from player.map import Map
from player.records import Records
from player.quest import Quests
from player.review import Reviewer, _garbled, _letters
from player.senses import COLS, PLAYER, ROWS, Senses
from player.watch import Watchers, health

MODEL, GPU_LIMIT_MB, NONES = "gemma4:e4b-it-q4_K_M", 1536, 3  # NONES: invalid replies in a row that end the run
CAPTION_CELLS, ORDER_CAP = 20, 25  # cells an area needs before the teacher captions it; decisions one order may continue without the decider
ORDER_ENDS = ("arrived", "beside", "stopped_short", "surprise", "route_failed", "blocked", "no_progress", "low_health")  # the wakes that end a standing order (new text ends it outside a battle)


@dataclass
class Sensed:
    env: object; senses: object; view: object; map: object; looks: object; letters: object; journal: object
    layouts: dict; texts: list; goal: str; step: int
    frame: object = None; picture: object = None; place_picture: object = None; unreached: tuple = None; asked: set = field(default_factory=set); unread: list = field(default_factory=list)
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
    own_goal: tuple = None  # under --free: (the actor's own goal, the decision it set it)
    goal_key: str = ""  # the card key of what the focus quest points at (the option it tags)
    recalled: list = field(default_factory=list)  # the hits of the last recall action: the next state shows them once
    kind_asked: set = field(default_factory=set)  # the looks the teacher was asked the kind of this run (see mode)
    names: dict = field(default_factory=dict)  # "track:<id>" or "look:<look>" -> the short name the teacher gave it


def runs_dir(): return Path(os.getenv("AVATAR_RUNS", "runs"))


SELF = "self.json"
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


KIND_CELLS = 12  # unnamed cells one teacher call names at most; the rest wait for a later decision


def _name_kinds(s, model):
    """See mode: the unnamed '*' and '+' cells on screen, one per look and never asked twice this run, and the unnamed tracked sprites on screen, one per track id; one teacher call
    on the enlarged map picture. Cell answers are kept as guesses on their looks, track answers as guesses on their track ids. True when any came back."""
    mp = s.map; mp.ascii(); shown = mp.shown
    if not shown: return False
    ax, ay, todo, tracks = *shown["origin"], {}, {}
    came = mp.way_in(mp.area)  # measured: the door the player came out of is not asked about (the namer called it a person)
    for c, g in shown["glyphs"].items():
        x, y, look = c[0] - mp.pos[0] + PLAYER[0], c[1] - mp.pos[1] + PLAYER[1], mp._look(mp.area, c)
        if g[:1] in ("*", "+") and c not in came and 0 <= x < COLS and 0 <= y < ROWS and (x, y) not in mp.masked and look and look not in s.kind_asked and not s.looks.label(look, teacher=True): todo.setdefault(look, c)
    for ident, (t, _) in mp.tracked.items():
        x, y = t.pos[0] - mp.pos[0] + PLAYER[0], t.pos[1] - mp.pos[1] + PLAYER[1]
        if t.area == mp.area and 0 <= x < COLS and 0 <= y < ROWS and ident not in mp.track_kind and ident not in s.kind_asked: tracks[ident] = t.pos
    picks = ([("look", look, c) for look, c in todo.items()] + [("track", ident, c) for ident, c in tracks.items()])[:KIND_CELLS]
    if not picks: return False
    s.kind_asked.update(key for _, key, _ in picks)
    named = {f"{c[0] - ax},{c[1] - ay}": (which, key, c) for which, key, c in picks}
    answers = teacher.kinds(model, card.map_grid(s.frame, mp), list(named))
    for cell, (kind, name) in answers.items():
        which, key, c = named[cell]
        if which == "look": s.looks.name_kind(key, kind, place=mp.area, cell=c, step=s.step)
        else: mp.track_kind[key] = [kind, "guess"]
        if name: s.names[f"{which}:{key}"] = name
    return bool(answers)


def _place(s, model, game):
    """One teacher call per area with enough cells, on the place's picture (the screen when there is none): its kind and what it looks like ('' when unanswered, so never asked twice).
    Asked again once the place has grown by half since the last look."""
    area = s.map.areas.get(s.map.area)
    picture = s.frame.convert("RGB").resize((s.frame.width * 3, s.frame.height * 3), Image.NEAREST) if hasattr(s.frame, "convert") else None  # the plain screen: on the labelled picture a town read as a tiled room (9/24 vs 23/24)
    if not area or picture is None or s.picture is None: return  # a world screen only (s.picture is drawn for one)
    cells = len(area.cells)
    second = area.kind is None and area.kind_seen is not None and cells >= area.looked_cells + 10  # a second look, on a screen with new cells, to confirm the kind
    if not (area.caption is None and cells >= CAPTION_CELLS or area.looked_cells and cells >= 1.5 * area.looked_cells or second): return
    got = teacher.place(model, picture, game) or {"kind": None, "looks_like": ""}
    if got["kind"] == area.kind_seen: area.kind = got["kind"]  # indoors / outdoors only once two looks agree
    area.kind_seen, area.caption = got["kind"], got["looks_like"]
    area.looked_cells = cells


def _order(s, option, wake, order):
    """The standing order after one decision: a destination option makes it (or renews it) unless the wake ends it; a menu pick or a repeat leaves it paused; anything else drops it."""
    if option.kind in card.DEST and option.kind != "exit":  # an exit is one leg in this area: carried out or not, it is done (a crossing that bumped was continued into the same wall)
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


def play(env, model, folder, *, goal, decisions, on_decision=None, progress="", atlas=None, quests=False, name="", see=False, game="", free=False):
    """`atlas`: an atlas folder (player.atlas.rebuild); its records load as guesses. `progress` prefixes the per-decision progress line on stderr (the bench and ladder put their episode or seed there).
    `name`: who the player is, given at start (bench states start after naming); without it the name typed at name entry is loaded from memory/self.json.
    `see`: a world card that carries the map also sends the enlarged screen, its cells labelled with the map's x,y (card.map_grid).
    `free`: the model gets the game state and replies with a list of actions (decide.act_list), run in order by act.run_actions; no options, no standing orders, no stepback."""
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
            if s.view.layout == "open" and not s.map.boxed: _crops(s)
            rv.records.see(s, None if free else model)  # under --free the actor sees the screen itself: no captions of sprite crops
            now = _snap(s, rv)
            if last and (now["closed"] > last["closed"] or now["readings"] != last["readings"]): s.map.epoch += 1  # the world may have changed: turned-back edges are testable again
            last = now
            if late: s.journal.credit(late[0], _new(late[1], now, s, heard), _cells(late[1], now), "read again, nothing new" if now.get("again", 0) > late[1].get("again", 0) else "")  # the screen the last decision led to is part of what it gave
            stuck = bool(q and s.journal.dry() and s.journal.dry() % STEP_BACK == 0 and card.untested(s))
            if not q and not free and s.journal.dry() and s.journal.dry() % STEP_BACK == 0 and (items := card.untested(s)): rv.stepback(model, s, items)
            order = s.order if s.order and s.order.n < ORDER_CAP and card.kind(s) == "world" else None  # a standing order goes on without asking the decider
            if see and not free and not order and card.kind(s) == "world": _name_kinds(s, model)  # new kinds are named before the card and its picture are built, so both show them
            if card.kind(s) == "world" and s.map.area and s.view.layout == "open": s.map.ascii(now=s.step); s.picture = card.map_grid(s.frame, s.map); s.place_picture = card.place_grid(s.map)  # the pictures of this decision, measured after the kinds
            else: s.picture = s.place_picture = None
            if not free: _place(s, model, game)  # the eyes read the picture: kind, look and ways out, once per area (under --free the actor reads the screen)
            opts = [] if order or free else card.options(s)
            pick = next((o.n for o in opts if o.kind == "cell"), None)  # the gridded picture goes out only on a decision that offers the grid option
            pictured = False if free else see and not pick and card.world_card(s, opts)  # under --free the actor reads text only: its picture changed no choice (11 of 12 points)  # the map picture, when the grid option is not on the card
            text = card.state(s, seen=pictured) if free else "" if order else card.card(s, opts, seen=pictured)
            s.frame.save(folder / "frames" / f"{n:06d}.png")
            fought = health(s.readings, "enemy") is not None  # a battle is on screen or was fought in this decision: its text is not a lead
            images = [] if free else [card.grid(s.frame)] if pick else [card.map_grid(s.frame, s.map)] if pictured else []
            if free: d = decide.act_list(model, text, [s.frame.convert("RGB").resize((s.frame.width * 3, s.frame.height * 3), Image.NEAREST)], game=game)  # one brain: the plain screen with the measured state
            else: d = None if order else decide.decide(model, text, len(opts), images, pick, check=lambda data: card.args(s, opts[data["do"] - 1], data), acts=any(o.kind in card.ACTS for o in opts), game=game)
            if free and d is not None and not d.actions: d = None  # an empty list is no reply
            if free and d is not None and d.remember: notes.add(s, d.remember, n)  # the model's fact, at the place it was said
            if free and d is not None and d.goal: s.own_goal = (d.goal, n)
            if free and d is not None and d.place_name and s.map.area in s.map.areas: s.map.areas[s.map.area].label = d.place_name
            row = {"step": n, "screen": card.kind(s), "place": (s.map.area and s.map.region()) or s.map.area, "tile": list(s.map.pos), "frame": f"frames/{n:06d}.png"}
            late = None; wake = None; actions = []
            note = "continue" if order else d.note if d else ""

            def unit(text, key, run):
                """One action (or the option of the old path), journalled: its entry opens before `run` and closes with what it changed. The next observation is credited to the last one."""
                nonlocal now, late
                entry = s.journal.open(n, text, note)
                before, shown = card.screen(s), s.frame
                wake = run()
                end = _snap(s, rv); late = (entry, end)
                s.journal.close(entry, wake=wake.kind, effects=wake.effects, outcome=wake.detail, key=key, cont=bool(order), info=wake.typed, new=_new(now, end, s, heard), cells=_cells(now, end),
                                idle=before is not None and card.screen(s) == before, nochange=wake.effects == ["no_change"] and card.kind(s) == "world", still=ImageChops.difference(shown.convert("RGB"), s.frame.convert("RGB")).getbbox() is None,
                                keys=list(wake.presses)[:12], at=wake.where or act.here(s))
                now = end
                return wake
            if d is None and not order:
                nones += 1; entry = s.journal.open(n, "no valid reply", "")
                s.journal.close(entry, wake="no_progress", effects=["no_change"], outcome="no valid reply")
                row.update(choice={"verb": "none", "target": None, "why": "", "text": "no valid reply"}, outcome={"effects": [], "wake": "no_valid_reply"})
                if nones >= NONES: stop = "3 invalid replies in a row"
            else:
                nones, area0 = 0, s.map.area
                if free:
                    res = act.run_actions(env, s, d.actions, unit)  # each action is journalled by unit as it runs; the list stops where the situation changed
                    wake = res[-1][1] or act.Wake("skipped", ["no_change"], [], res[-1][2])
                    verb, target, what = d.actions[0]["do"], None, "; ".join(t for t, _, _ in res)
                    actions = [{"do": a["do"], "args": {x: v for x, v in a.items() if x != "do"}, "wake": w.kind if w else "skipped"} for a, (_, w, _) in zip(d.actions, res)]
                else:
                    option = order.option if order else opts[d.do - 1]
                    if option.kind in card.ACTS: option = replace(option, text=card.act_text(option.kind, d.args))  # the journal and trace say where this go or step went
                    target = card.target(option, s)
                    key = card.act_key(s, option.kind, d.args) if option.kind in card.ACTS and d else card.okey(option.kind, option.target, s)  # a go or step is counted by the cell it heads for
                    rv.use(option, n)
                    wake = unit(("continue: " if order else "") + option.text, key, lambda: act.carry_out(env, s, option, d.keys or (["A"] if option.kind == "buttons" else []) if d else [], d.cell if d else None, d.args if d else None))
                    verb, what = "continue" if order else option.kind, option.text
                fought |= wake.kind == "battle_end"
                if wake.typed and (m := re.search(r'now "([^"]*)"', wake.typed)):
                    s.typed |= {x for x in re.split(r"\W+", m.group(1).upper()) if len(x) >= 3}
                    if (typed_name := " ".join(m.group(1).split())) and not s.name: write_name(mem, typed_name, "typed"); named(s, typed_name)  # the first name entry only: a later field (a nickname) is not the player's name
                if len(s.texts) > seen[1]: s.text_at = n
                for t in s.texts[seen[1]:]:  # the game naming the player ("So your name is RED!") is as good as the name typed
                    if (m := GIVEN.search(" ".join(t.split()))) and m.group(1) != getattr(s, "name", ""): write_name(mem, m.group(1), "game"); named(s, m.group(1))
                act.save_said(s)
                _teach(s, model)
                if order: order.n += 1
                if not free: s.order = _order(s, option, wake, order or s.order)
                row.update(choice={"verb": verb, "target": target, "why": note, "text": what}, outcome={"effects": wake.effects, "wake": wake.kind})
                if free: row["actions"] = actions
            rv.records.hear(s)
            if not free: rv.step(model, s, fought)  # under --free the actor reads the game's words itself and keeps its own goal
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
                    listed = {"actions": actions} if free else {"options": [{"n": o.n, "text": o.text, "kind": o.kind} for o in opts]}
                    f.write(json.dumps({"step": n, "run": folder.name, "event": ev, **listed,
                                        "journal": s.journal.lines(6), "places": {a.id: a.name or a.caption for a in s.map.areas.values() if a.name or a.caption}},
                                       ensure_ascii=False) + "\n")
            last_area = s.map.area
            if q and not order and new: q.step(model, s, ev, [] if free else opts)  # this decision's event, asked now: the next card is built from the answer, and no quest call picks an option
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
    ap.add_argument("--quests", action="store_true", help="the quest log (Q1-Q4) instead of the reviewer's leads as the card's directives")
    ap.add_argument("--see", action="store_true", help="send the enlarged screen with the map's x,y labels on world cards")
    ap.add_argument("--game", default="", help="the game's name; the model is told it and may use what it knows about the game")
    ap.add_argument("--free", action="store_true", help="the model gets the game state and replies with a list of actions (walk_to, step, use, press, explore, pick, type)")
    a = ap.parse_args(argv)
    if a.window and (a.state or a.live): ap.error("--window plays the window as it is: no --state or --live")
    if not (a.window or a.state or a.boot): ap.error("one of --state, --boot or --window is required")
    used = 0 if provider_of(a.model) else gpu_used_mb()  # a hosted API needs no local GPU
    if used > GPU_LIMIT_MB:
        print(f"refusing to start: {used} MB of GPU memory is already in use (limit {GPU_LIMIT_MB} MB); another model session may be running", file=sys.stderr)
        return 2
    folder = runs_dir() / a.run; seed_stores(folder)
    model, state = open_model(a.model, folder), str(a.state) if a.state else None
    def work(env):
        if a.boot: _boot(env)
        result = play(env, model, folder, goal=a.goal, decisions=a.decisions, quests=a.quests, see=a.see, game=a.game, **({"free": True} if a.free else {}), on_decision=on_decision and (lambda n, row: on_decision(env, folder, n, row)))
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
