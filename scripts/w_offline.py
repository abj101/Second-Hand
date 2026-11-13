"""Offline gate for fix packet W on a finished run (read-only): the run's own frames, memory and cached model calls pushed through the real card, act and journal code.
No model call unless --model is given (then one local call for the goal check); no boot. The sweep replay loads checkpoint 55 into a fresh emulator.
  python scripts/w_offline.py runs/v3_ladder_fixm_s1 [--model TAG] [--replay]  ->  .tmp/v3/w/offline.json"""
import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from player import act, card, review, run as prun
from player.journal import Journal
from player.letters import Letters
from player.map import Map
from player.senses import Senses

_spec = importlib.util.spec_from_file_location("screens", Path(__file__).resolve().parents[1] / "tests/player/screens.py")  # a stray site-packages `tests` hides the namespace package
screens = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(screens)

args = [a for a in sys.argv[1:] if not a.startswith("--")]; run = Path(args[0])
jl = lambda p: [json.loads(l) for l in (run / p).read_text(encoding="utf-8").splitlines() if l.strip()]
trace, journal, calls, leads = {r["step"]: r for r in jl("trace.jsonl")}, jl("memory/journal.jsonl"), jl("calls.jsonl"), json.loads((run / "memory/leads.json").read_text(encoding="utf-8"))
tmp = Path(tempfile.mkdtemp()); letters = Letters(run / "letters.jsonl"); out = {}


def at(n, memory=None):
    """A Sensed on the run's frame `n` (the screen decision n saw), with the run's letter table; `memory`: a map folder to restore."""
    s = screens.sensed(tmp / f"s{n}"); s.letters = letters
    s.frame = Image.open(run / "frames" / f"{n:06d}.png"); s.view = Senses().view(s.frame); s.step = n
    if memory:
        s.map = Map.load(memory, folder=tmp / f"m{n}", looks=s.looks); s.map.resume = False
        s.map.area, s.map.pos = trace[n]["place"] if trace[n]["place"] in s.map.areas else "a2", tuple(trace[n]["tile"])
    return s


def map_copy(upto=None):
    """A copy of the run's final map with the current area/position of step `upto`, and (if given) the edges created after it dropped."""
    d = tmp / "memory"; d.mkdir(exist_ok=True); doc = json.loads((run / "memory/map.json").read_text(encoding="utf-8"))
    if upto:
        doc["edges"] = [e for e in doc["edges"] if e["step"] <= upto]; doc["areas"] = [a for a in doc["areas"] if a["id"] != "a3"]
        doc["exits"] = [e for e in doc["exits"] if e["to_area"] != "a3"]
    doc["current"] = {"area": "a2", "pos": list(trace[upto + 1 if upto else 43]["tile"])}  # the checkpoint of step N is the screen decision N+1 saw
    (d / "map.json").write_text(json.dumps(doc), encoding="utf-8")
    return d


# 1 + 2: step 3's press (frame 3 -> frame 4) reports a text field change; the card at step 3 has one typing option, not rows
s3, s4 = at(3), at(4)
out["typed_at_3"] = card.typed(card.rows(s3), card.rows(s4))
out["options_at_3"] = [(o.kind, o.text) for o in card.options(s3)]
out["rows_at_3"] = [o.text for o in card.options(s3) if o.kind == "pick"]

# 3: the card at step 43 names the PC as a menu already opened. The edge the PC text came from takes the rows of the menu on frame 42 through the real act.opened.
s = at(43, map_copy())
pc = s.map.edges.get(("a2", tuple(trace[43]["tile"]), "UP"))  # the cell the PC text came from (lead L7)
if pc:
    pc.opens = []; menu_screen = at(42); menu_screen.map = s.map; a = act._Act(SimpleNamespace(), menu_screen); a.asked = pc; a.note()
    out["pc_opens"] = pc.opens
out["options_at_43"] = [o.text for o in card.options(s)]
out["pc_named_as_menu"] = any(o.text.startswith(("D1: open the menu", "open the menu")) or "open the menu" in o.text for o in card.options(s))

# 4: the cards at 61 and 64 have one folded re-read line (every source read twice or more is taken to have shown the same text each time: the stored edge has no per-read record)
for n in (61, 64):
    s = at(n, map_copy())
    pc_edge = s.map.edges.get(("a2", (-3, -4), "UP")); pc_edge.opens = pc.opens if pc else []
    for e in s.map.edges.values():
        if e.asked["text"] >= 2: e.again = e.asked["text"] - 1
    s.objectives = [l for l in leads if l["status"] in ("open", "reached")]
    texts = [o.text for o in card.options(s)]
    out[f"options_at_{n}"] = texts
    out[f"folded_lines_at_{n}"] = sum("re-read something already read" in t for t in texts)
    out[f"source_lines_at_{n}"] = sum("pressing A there showed" in t for t in texts)

# 5: step 43 does not reset dry. The lead that closed at 43 was closed by `_again`; the story rule no longer counts it.
closed43 = [l for l in leads if l["status"] == "closed" and (l.get("evidence") or {}).get("step") in (43, 44)]
out["closed_around_43"] = [(l["id"], l["evidence"]) for l in closed43]
def dry_after(entries, drop):
    d = 0
    for e in entries: d = d + 1 if not [x for x in e.get("new", []) if not (drop and x == "lead closed")] else 0
    return d
upto = [e for e in journal if e["step"] <= 44]
out["dry_at_44_before"], out["dry_at_44_after"] = dry_after(upto, False), dry_after(upto, all((l.get("evidence") or {}).get("again") for l in closed43) and bool(closed43))
j = Journal(tmp / "j.jsonl"); j.entries = [{**e, "new": [x for x in e.get("new", []) if not (x == "lead closed" and e["step"] == 43)], **({"info": "read again, nothing new"} if e["step"] == 43 else {})} for e in upto]
out["journal_line_43"] = next(l for l in j.lines(30) if l.startswith("#43 "))

# 6: the goal at 44 (needs --model: one local call with the new reviewer prompt on the cached input of the call that wrote the PC goal)
if "--model" in sys.argv:
    from agent.model import Ollama
    tag = sys.argv[sys.argv.index("--model") + 1]; model = Ollama(tag)
    call = next(c for c in calls if c["role"] == "review" and c["step"] == 42)
    prompt = {}
    review.propose(SimpleNamespace(ask=lambda system, *a, **k: prompt.update(system=system)), ["x"], ["x"], [], [], None, (), {})  # the real system prompt, captured
    reply = review._ask(model, "review", prompt["system"], call["user"], [], review.SCHEMA) or {}
    out["goal_at_42_new_prompt"] = reply.get("goal"); out["goal_at_42_old"] = json.loads(call["response"]).get("goal") if isinstance(call["response"], str) else call["response"].get("goal")

# 7: a replay of the sweep at 58 on checkpoint 55 with the map as of 55: sweeps are picked as the decider did until the stairs are reached; the untried count after each is reported
if "--replay" in sys.argv:
    from agent.env_pyboy import PyBoyEnv
    from agent.observer import wait_settled
    rows_ = []
    for label, cap in (("old cap 20", 20), ("new cap", act.BATCH)):
        act.BATCH = cap
        folder = tmp / f"replay_{cap}"; folder.mkdir(); shutil.copy(run / "looks.jsonl", folder / "looks.jsonl")
        env = PyBoyEnv(state=str(run / "checkpoint/000055/pyboy.state"))
        try:
            s = at(56); s.env = env; s.senses = Senses(); s.senses.listen(env.screenshot(), 0)
            s.map = Map.load(map_copy(55), folder=folder / "m", looks=s.looks); s.map.resume = True
            s.looks = s.map.looks
            prun._observe(s); print("replay at", s.map.area, s.map.pos, trace[56]["tile"], s.view.layout, file=sys.stderr)
            line = []
            for i in range(4):
                left0 = len(s.map.untried()); opt = card.Option(1, "explore", "look around", None, "measured")
                wake = act.carry_out(env, s, opt); prun._observe(s)
                line.append({"sweep": i + 1, "untried_before": left0, "untried_after": len(s.map.untried()), "wake": wake.kind, "detail": wake.detail[:90], "area": s.map.area})
                if s.map.area != "a2": break
        finally: env.close()
        rows_.append({label: line})
    out["sweep_replay"] = rows_
    act.BATCH = 100

out["pass"] = bool(out["typed_at_3"] and [k for k, _ in out["options_at_3"]].count("type") == 1 and not out["rows_at_3"] and out["pc_named_as_menu"]
                   and out["folded_lines_at_61"] == 1 and out["folded_lines_at_64"] == 1 and out["dry_at_44_after"] > out["dry_at_44_before"])
Path(".tmp/v3/w").mkdir(parents=True, exist_ok=True); Path(".tmp/v3/w/offline.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=1))
