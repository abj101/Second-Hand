"""Packet K change 5, offline: for stored checkpoints of runs/v3_ladder_v3v2_s1 with a person or door on screen, ask the decider for the grid cell
and score it against the tracker's cell (Map.things of the first view). Local model only.  python scripts/k_grid.py   ->  .tmp/v3/k/grid.json"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.argv = sys.argv[:1]
src = Path(__file__).with_name("k_offline.py").read_text(encoding="utf-8").split("out = {}")[0]
exec(compile(src, "k_offline.py", "exec"))  # load(), RUN and the imports
from player import decide  # noqa: E402

model = prun.open_model(prun.MODEL, Path(".tmp/v3/k/grid_calls"))
rows = []
for cp in sorted(int(p.name) for p in (RUN / "checkpoint").iterdir()):
    if len(rows) >= 10: break
    env, s = load(cp)
    try:
        if s.view.layout != "open" or not s.map.area: continue
        seen = [(t.kind, (t.pos[0] - s.map.pos[0] + 4, t.pos[1] - s.map.pos[1] + 4)) for t in s.map.things() if t.kind in ("person", "door")]
        seen = [(k, c) for k, c in seen if 0 <= c[0] < 10 and 0 <= c[1] < 9 and c != (4, 4)]
        if not seen: continue
        kind, (c, r) = seen[0]; truth = f"{chr(65 + c)}{r + 1}"
        text = f"Goal: walk to the {kind} you can see and press A.\nOptions:\n1. walk to a cell on the grid and press A (give \"cell\": a letter and a number from the gridded picture)"
        d = decide.decide(model, text, 1, [card.grid(s.frame)], 1)
        rows.append({"checkpoint": cp, "kind": kind, "truth": truth, "said": d.cell if d else None, "right": bool(d and d.cell == truth)})
    finally: env.close()
out = {"n": len(rows), "right": sum(r["right"] for r in rows), "rows": rows}
Path(".tmp/v3/k/grid.json").write_text(json.dumps(out, indent=1), encoding="utf-8"); print(json.dumps(out, indent=1))
