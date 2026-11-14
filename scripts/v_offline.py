"""Offline gate for packet V on runs/v3_ladder_v3all_s1 (read-only), no model calls, headless emulator only:
for the first sight of each area (a checkpoint state), the believed kind of every screen cell (Map.believe, from the looks the run knew BEFORE that area: rows up to the first-sight step)
is compared with the RAM collision grid (scripts/truth_pokered: scoring only, never in player/), and the untried count is read.
  python scripts/v_offline.py [RUN]   ->  .tmp/v3/v/offline.json"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.env_pyboy import PyBoyEnv, find_rom  # noqa: E402
from player import run as prun  # noqa: E402
from player.journal import Journal  # noqa: E402
from player.letters import Letters  # noqa: E402
from player.looks import LookTable  # noqa: E402
from player.map import WALK, Map  # noqa: E402
from player.senses import COLS, PLAYER, ROWS, Senses  # noqa: E402
from scripts.truth_pokered import world  # noqa: E402

RUN = Path(sys.argv[1] if len(sys.argv) > 1 else Path(prun.runs_dir()) / "v3_ladder_v3all_s1")
trace = [json.loads(l) for l in (RUN / "trace.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
first = {}  # open-world area -> first decision seen in it
for r in trace:
    if r["screen"] == "world" and r["place"] not in first: first[r["place"]] = r["step"]
checkpoints = sorted(int(p.name) for p in (RUN / "checkpoint").iterdir())


def sample(area, step):
    """Believed vs true walkability of the cells on the first screen in `area` at the checkpoint that follows decision `step`."""
    cp = next(c for c in checkpoints if c >= step)
    work = Path(tempfile.mkdtemp())
    rows = [l for l in (RUN / "looks.jsonl").read_text(encoding="utf-8").splitlines() if l.strip() and (lambda r: r.get("step", 0) < step or r.get("step", 0) == step and r["label"].startswith("kind:"))(json.loads(l))]  # what the run knew before this area: presses before it, and the teacher's labels of its first decision (they come before the first option)
    (work / "looks.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8"); shutil.copy2(RUN / "letters.jsonl", work / "letters.jsonl")
    looks = LookTable(work / "looks.jsonl", "v", crops=RUN / "looks.crops")
    env = PyBoyEnv(find_rom(), state=str(RUN / f"checkpoint/{cp:06d}/pyboy.state"))
    try:
        s = prun.Sensed(env, Senses(), None, Map(work / "memory", looks), looks, Letters(work / "letters.jsonl"), Journal(work / "memory/journal.jsonl"), {}, [], "g", 0)
        env.listen(s.senses.listen); s.senses.listen(env.screenshot(), 0); s.step = cp
        prun._observe(s)
        if s.view.layout != "open" or not s.map.area: return {"area": area, "checkpoint": cp, "skipped": f"layout {s.view.layout}"}
        truth = world(env)["passable"]
        by_kind, right, wrong, unknown, cells = {}, 0, 0, 0, 0
        for r in range(ROWS):
            for c in range(COLS):
                if (c, r) == PLAYER: continue
                kind, source, _ = s.map.believe(s.map.area, s.map._cell(c, r)); cells += 1
                if kind == "unknown": unknown += 1; continue
                ok = (kind in WALK) == bool(truth[r][c]); right += ok; wrong += not ok
                k = by_kind.setdefault(f"{kind}/{source}", {"right": 0, "wrong": 0}); k["right" if ok else "wrong"] += 1
        return {"area": area, "checkpoint": cp, "cells": cells, "unknown": unknown, "match_of_believed": round(right / max(1, right + wrong), 3), "match_of_all_cells": round(right / cells, 3),
                "by_kind_source": by_kind, "untried": len(s.map.untried())}
    finally: env.close()


out = {"run": str(RUN), "first_sight": {a: sample(a, st) for a, st in first.items() if a}}
seen = [v for v in out["first_sight"].values() if "cells" in v]
out["overall"] = {"match_of_believed": round(sum(v["match_of_believed"] * (v["cells"] - v["unknown"]) for v in seen) / max(1, sum(v["cells"] - v["unknown"] for v in seen)), 3),
                  "match_of_all_cells": round(sum(v["match_of_all_cells"] * v["cells"] for v in seen) / max(1, sum(v["cells"] for v in seen)), 3)}
Path(".tmp/v3/v").mkdir(parents=True, exist_ok=True); Path(".tmp/v3/v/offline.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=1))
