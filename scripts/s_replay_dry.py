"""Replay a run's journal under round-4 progress rules: no text or readout counts when the screen after the decision is a menu, a text must not be near one heard, readouts are dropped
(history cannot tell a bar from a name). Prints dry per decision and where 12 is reached. usage: python scripts/s_replay_dry.py runs/<name> [from]"""
import difflib
import json
import re
import sys
from pathlib import Path

d, start = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 1
E = [json.loads(l) for l in (d / "memory/journal.jsonl").read_text(encoding="utf-8").splitlines()]
T = [json.loads(l) for l in (d / "trace.jsonl").read_text(encoding="utf-8").splitlines()]
heard, dry, out = [], 0, []
for e in E:
    after = T[e["n"]]["screen"] if e["n"] < len(T) else "world"
    keep = []
    for x in e.get("new", []):
        if x.startswith("text '"):
            l = "".join(c for c in x[6:-1].lower() if c.isalpha())
            if after == "menu" or not l or any(l in h or h in l or difflib.SequenceMatcher(None, l, h).ratio() >= .7 for h in heard): continue
            heard.append(l)
        elif x == "readout changed": continue
        keep.append(x)
    dry = 0 if keep else dry + 1
    out.append((e["n"], after, dry))
print(" ".join(f"{n}:{k[0]}{dr}" for n, k, dr in out if n >= start))
print("dry reaches 12 at decisions:", [n for n, _, dr in out if dr == 12])
