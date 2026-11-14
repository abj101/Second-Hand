"""Offline gate for packet K on runs/v3_ladder_v3v2_s1 (read-only), its own looks.jsonl, headless emulator, no model calls:
  card at 12 lists the mat exit and a Mom/TV/table thing; the pick at 31 mints no area and the card after it offers A and B; A1 at 12 is reported unreachable.
  python scripts/k_offline.py [RUN]   ->  .tmp/v3/k/offline.json"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.env_pyboy import PyBoyEnv, find_rom  # noqa: E402
from player import act, card  # noqa: E402
from player import run as prun  # noqa: E402
from player.journal import Journal  # noqa: E402
from player.letters import Letters  # noqa: E402
from player.looks import LookTable  # noqa: E402
from player.map import Map  # noqa: E402
from player.senses import Senses  # noqa: E402

RUN = Path(sys.argv[1] if len(sys.argv) > 1 else Path(prun.runs_dir()) / "v3_ladder_v3v2_s1")


def load(cp):
    """(env, sensed) at checkpoint `cp` with the run's own looks, observed once."""
    work = Path(tempfile.mkdtemp())
    shutil.copy2(RUN / "looks.jsonl", work / "looks.jsonl"); shutil.copy2(RUN / "letters.jsonl", work / "letters.jsonl")
    looks = LookTable(work / "looks.jsonl", "k", crops=RUN / "looks.crops")
    env = PyBoyEnv(find_rom(), state=str(RUN / f"checkpoint/{cp:06d}/pyboy.state"))
    s = prun.Sensed(env, Senses(), None, Map(work / "memory", looks), looks, Letters(work / "letters.jsonl"), Journal(work / "memory/journal.jsonl"), {}, [], "g", 0)
    env.listen(s.senses.listen); s.senses.listen(env.screenshot(), 0); s.step = cp
    s.frame = env.screenshot(); s.view = s.senses.view(s.frame); prun._observe(s)
    return env, s


out = {}
env, s = load(15)  # the house, ground floor (decision 12 is in it)
opts = card.options(s)
out["card12"] = {"layout": s.view.layout, "area": s.map.area, "options": [o.text for o in opts], "things": [(t.kind, t.pos) for t in s.map.things()]}
out["card12"]["mat_exit"] = any(o.kind == "exit" and "go through the way out" in o.text for o in opts)
out["card12"]["person_thing"] = any(t.kind in ("person", "object", "counter", "sign") for t in s.map.things())
a = act._Act(env, s); status = a.to_cell("A1")  # no route: the corner of the picture is outside the room
out["a1"] = {"status": status, "info": a.info, "option_text": [o.text for o in card.options(s) if o.kind == "cell"]}
for _ in range(6): act._Act(env, s).press("DOWN")  # walk south until the mat and the black below it are on screen
prun._observe(s)
out["south"] = {"pos": s.map.pos, "ways": s.map.ways(), "rim_first": [(r, at, d) for r, at, d in s.map.rim()[:3]], "cut_pairs_in_table": sum(1 for by in s.looks.pairs.values() if any(c["cut"] for c in by.values()))}
env.close()

env, s = load(25)  # the menu is open at 25: close it (the room is seen), open it again as the run did, then pick AAA
_a = act._Act(env, s); _a.press("START"); prun._observe(s); _a.press("START"); prun._observe(s)
out["menu"] = {"layout": s.view.layout, "kind": card.kind(s), "areas": sorted(s.map.areas), "options": [o.text for o in card.options(s)]}
pick = next((o for o in card.options(s) if o.kind == "pick" and "AAA" in o.text), None)
if pick:
    act.carry_out(env, s, pick); prun._observe(s)
    out["after_pick31"] = {"areas": sorted(s.map.areas), "boxed": bool(s.map.boxed), "kind": card.kind(s), "options": [o.text for o in card.options(s)]}
env.close()
Path(".tmp/v3/k").mkdir(parents=True, exist_ok=True)
Path(".tmp/v3/k/offline.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
print(json.dumps(out, indent=1))
