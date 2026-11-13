"""Packet S offline check: replay recorded runs through the progress rules (dry count, option tallies, step-back firing, option order). Read-only.
  python scripts/s_offline.py RUN_FOLDER...
`new` is what the record shows: a place first seen, a text not read before. Cells and readouts are not recorded, so this counts fewer new things than the live run: it fires the step back early, never late."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from player.journal import Journal  # noqa: E402
from player.review import _garbled, _letters, rows  # noqa: E402

STALL, FIRE = 40, 15  # a gap between rungs this long is a stall; the step back must fire within FIRE decisions of its start


def rungs(folder):
    first = {}
    for r in rows(Path(folder) / "truth.jsonl"):
        for name, hit in (("bedroom", r["map"] == 37), ("pallet", r["map"] == 0 and r.get("map_h", 1) > 0), ("lab", r["map"] == 40), ("party", r["party"] >= 1), ("route1", r["map"] == 12)):
            first.setdefault(name, r["step"]) if hit else None
    return first


def replay(folder, tmp):
    folder = Path(folder); trace = rows(folder / "trace.jsonl"); texts = rows(folder / "memory" / "texts.jsonl")
    j, heard, places, fires, dry_at = Journal(Path(tmp) / f"{folder.name}.jsonl"), set(), set(), [], {}
    j.entries.clear()
    for i, r in enumerate(trace):
        nxt = trace[i + 1] if i + 1 < len(trace) else r
        new = [f"area {nxt['place']}"] if nxt["place"] and nxt["place"] not in places and not places.add(nxt["place"]) else []
        for t in texts:
            if t["step"] == r["step"] and not _garbled(t["text"]) and _letters(t["text"]) not in heard: heard.add(_letters(t["text"])); new.append("text")
        c = r["choice"]
        j.entries.append({"n": i + 1, "step": r["step"], "option": c["text"][:70], "key": None if c["verb"] == "none" else f"{c['verb']} {json.dumps(c['target'])}", "cont": c["verb"] == "continue", "new": new, "wake": "x", "effects": []})
        dry_at[r["step"]] = j.dry()
        if j.dry() and j.dry() % 12 == 0: fires.append(r["step"])
    return j, fires, dry_at


def main(folders):
    import tempfile
    tmp = tempfile.mkdtemp()
    for folder in folders:
        first = rungs(folder); j, fires, dry_at = replay(folder, tmp); steps = sorted(first.values()); n = len(j.entries)
        print(f"{Path(folder).name}: {n} decisions, rungs {first}; {len(fires)} step backs, the first at {fires[:3]}")
        for a, b in [(a, b) for a, b in zip(steps, [*steps[1:], n]) if b - a >= STALL]:  # a rung gap: new places and texts may still turn up in it
            hit = next((f for f in fires if f >= a), None)
            print(f"  rung gap {a}-{b}: first step back at {hit}, {hit - a if hit else 'n/a'} after the rung")
        last_new = max((e["n"] for e in j.entries if e["new"]), default=0); hit = next((f for f in fires if f > last_new), None)  # the final stall: nothing new from here to the end
        mid = Journal(Path(tmp) / "x.jsonl"); mid.entries = j.entries[:hit]; tail = mid.entries[-12:]; stuck = mid.stuck()
        print(f"  final stall: last new thing at {last_new}; first step back after it at {hit} ({hit - last_new} later, {'within' if hit - last_new <= FIRE else 'LATE'} {FIRE})")
        print(f"  at that step back {sum(e['key'] in stuck for e in tail)} of its last 12 picks were options now stuck (last on the card); stuck: {sorted(k[:50] for k in stuck)[:5]}")
        print("  most picked:", [(k[:50], len(p)) for k, p in sorted(mid.picks().items(), key=lambda kp: -len(kp[1]))[:4]])


if __name__ == "__main__": main(sys.argv[1:])
