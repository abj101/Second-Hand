"""Offline quest events: real moments from run folders, one packet each through `player.quest.Quests.packet`, two calls, no emulator.

  python scripts/quest_events.py [--reps 3] [--model gemma4:e4b-it-q4_K_M] [--dry]

`scripts/quest_events.json` names each case by its run folder and step; the event, its options and its journal come from that run's memory/events.jsonl,
so the packet is built by the same code and from the same bytes the live run had, with the name its bench state carries and the quest log the case's goal
starts. The expected answers are read from the stitched text by hand. Every call is without thinking.
"""
import argparse
import json
import statistics
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.model import Ollama  # noqa: E402
from bench.run import runs_dir  # noqa: E402
from player.card import Option, okey  # noqa: E402
from player.quest import FACE, Quests, _letters, _norm  # noqa: E402

SPEC = Path(__file__).with_name("quest_events.json")
OUT = Path(".tmp/q4/quest_events.json")


class Log:
    """The events of each run, by step."""

    def __init__(self, root): self.root, self.cache = Path(root), {}

    def row(self, run, step):
        if run not in self.cache:
            folder = self.root / run / "memory" / "events.jsonl"
            self.cache[run] = {r["step"]: r for r in (json.loads(l) for l in folder.read_text(encoding="utf-8").splitlines() if l.strip())}
        return self.cache[run][step]


def stand(row, case):
    """The little of `Sensed` the packet and the code rules read: who the player is, the place, its names and the decisions before it."""
    ev, places, area = row["event"], row.get("places") or {}, row["event"].get("area") or "a1"
    s = SimpleNamespace(step=row["step"], refused={}, typed=set(), name=case.get("name") or "", records=None,
                        journal=SimpleNamespace(lines=lambda k=6: row.get("journal") or []))
    s.map = SimpleNamespace(area=area, pos=(0, 0), region=lambda: None,
                            areas={a: SimpleNamespace(name=n, caption=None) for a, n in places.items()} | {area: SimpleNamespace(name=places.get(area), caption=None)})
    return s


def options(row):
    """The row's options, each destination keeping a handle: the offline card has no cells, so its key is the option's own bearing here."""
    area = row["event"].get("area") or "a1"
    return [Option(o["n"], o.get("kind") or "press", o["text"],
                   SimpleNamespace(area=area, pos=None, dir=None, bearing=f"o{o['n']}", name="", handle="") if (o.get("kind") in FACE) else None, "measured")
            for o in row.get("options") or []]


def valid_wants(data): return isinstance(data, dict) and isinstance(data.get("understood"), str) and isinstance(data.get("wants"), list)
def valid_done(data, ids): return isinstance(data, dict) and set(ids) <= set(data) and all(isinstance(data[i], dict) and "happened" in data[i] for i in ids)


def run_case(q, model, case, row):
    """One event: the packet the live run would build, the two calls, the code's verdict. The quest log is the one the case's goal starts."""
    ev, opts, s = row["event"], options(row), stand(row, case)
    e, before = case["expect"], len(q.quests)
    r = q.step(model, s, ev, opts)
    words = [next(x for x in q.quests if x["id"] == i)["words"] for i in [*r["added"], *r["evidence"]]]
    ids = [x["id"] for x in q.shown()]
    added = {x["id"] for x in q.quests[before:]}
    focus = (q.focus() or {}).get("id")
    keys = {okey(o.kind, o.target, s) for o in opts if o.kind in FACE and getattr(o.target, "pos", None) is not None}  # only a card with cells can be linked
    targets = [next(x for x in q.quests if x["id"] == i).get("target") or "" for i in [*r["added"], *r["evidence"]]]
    wanted, want = e.get("wants") or [], e.get("focus") or []
    return {"valid": (not r["wants"] or valid_wants(r["wants"])) and (not r["done"] or valid_done(r["done"], ids)),
            "seconds": r["seconds"], "calls": r["calls"], "packet_chars": len(r["packet"]),
            "added": r["added"], "evidence": r["evidence"], "closed": r["closed"], "rejected": [x["why"] for x in r["rejected"]],
            "want_hit": bool(wanted) and any(_letters(p) in _letters(w) for p in wanted for w in words), "want_wanted": bool(wanted),
            "junk": len(r["added"]) if not wanted else 0, "repeat_kept": (not r["added"]) if e.get("evidence") else None,
            "closed_hit": set(e.get("closes") or []) <= set(r["closed"]), "close_wanted": bool(e.get("closes")),
            "false_close": sorted(set(r["closed"]) - set(e.get("closes") or [])),
            "focus": focus, "focus_right": (focus in want) or ("new" in want and focus in added),
            "target_ok": (any(t in keys for t in targets) if e.get("target") == "any" and keys else None),
            "packet": r["packet"], "reply": {"wants": r["wants"], "done": r["done"]}}


def metrics(rows, chains):
    def pct(k):
        v = sorted(r[k] for r in rows)
        return v[min(len(v) - 1, int(.95 * len(v)))] if v else None
    pos = [r for r in rows if r["want_wanted"]]
    neg = [r for r in rows if not r["want_wanted"] and not r["close_wanted"]]
    rep = [r for r in rows if r["repeat_kept"] is not None]
    recv = [r for r in rows if r["close_wanted"]]
    targets = [r for r in rows if r["target_ok"] is not None]
    secs = sorted(r["seconds"] for r in rows)
    return {"n": len(rows), "valid": sum(r["valid"] for r in rows), "valid_share": round(sum(r["valid"] for r in rows) / max(1, len(rows)), 3),
            "p50": secs[len(secs) // 2] if secs else None, "p95": pct("seconds"), "calls_per_event": round(statistics.mean(r["calls"] for r in rows), 2),
            "p95_packet_chars": pct("packet_chars"),
            "positives": len(pos), "want_recall": round(sum(r["want_hit"] for r in pos) / max(1, len(pos)), 3),
            "negatives": len(neg), "junk_adds": sum(r["junk"] for r in neg),
            "repeat_cases": len(rep), "repeat_kept": sum(bool(r["repeat_kept"]) for r in rep),
            "done_cases": len(recv), "done_recall": round(sum(r["closed_hit"] for r in recv) / max(1, len(recv)), 3),
            "false_closes": sum(1 for r in rows if r["false_close"]),
            "focus_right": round(sum(r["focus_right"] for r in rows) / max(1, len(rows)), 3),
            "target_cases": len(targets), "target_right": sum(bool(r["target_ok"]) for r in targets),
            "chains_drifted": sum(1 for c in chains if c["drift"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3); ap.add_argument("--model", default="gemma4:e4b-it-q4_K_M"); ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    spec, log = json.loads(SPEC.read_text(encoding="utf-8")), Log(runs_dir())
    if a.dry:  # the packets only: no model
        with tempfile.TemporaryDirectory() as tmp:
            for case in spec["cases"]:
                q = Quests(Path(tmp) / case["id"], goal=case["goal"])
                row = log.row(case["run"], case["step"])
                print("=" * 20, case["id"]); print(q.packet(stand(row, case), row["event"]))
        return
    model, rows, chains = Ollama(a.model), [], []
    with tempfile.TemporaryDirectory() as tmp:
        for rep in range(a.reps):
            for case in spec["cases"]:
                q = Quests(Path(tmp) / str(rep) / case["id"], goal=case["goal"])
                r = run_case(q, model, case, log.row(case["run"], case["step"]))
                rows.append({**r, "case": case["id"], "rep": rep})
                print(json.dumps({"rep": rep, "case": case["id"], "valid": r["valid"], "added": r["added"], "evidence": r["evidence"], "closed": r["closed"],
                                  "focus": r["focus"], "s": r["seconds"]}), flush=True)
            for chain in spec["chains"]:
                q, last = Quests(Path(tmp) / str(rep) / chain["id"], goal=chain["goal"]), {}
                for case in chain["events"]:
                    last = run_case(q, model, case, log.row(case["run"], case["step"]))
                    if not last["valid"]: break
                focus = q.focus()
                words = _letters((focus or {}).get("words") or "")
                drift = not any(_letters(p) in words for p in chain["expect_focus"]) if chain["expect_focus"] else focus is not None
                chains.append({"id": chain["id"], "rep": rep, "valid": last.get("valid"), "focus": (focus or {}).get("id"), "drift": drift})
                print(json.dumps({"rep": rep, "chain": chain["id"], "valid": last.get("valid"), "focus": (focus or {}).get("id"), "drift": drift}), flush=True)
        out = {**metrics(rows, chains), "chains": chains, "rows": rows}
    gate = {"valid": out["valid_share"] >= .95, "want_recall": out["want_recall"] >= .8, "junk": out["junk_adds"] <= 2,
            "done_recall": out["done_recall"] >= .8, "false_closes": out["false_closes"] <= 1, "focus": out["focus_right"] >= .8,
            "target": out["target_right"] >= .7 if out["target_cases"] else None}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"gate": gate, "pass": all(v for v in gate.values() if v is not None), **out}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"gate": gate, "pass": all(v for v in gate.values() if v is not None),
                      **{k: v for k, v in out.items() if k not in ("rows", "chains")}}, indent=1))


if __name__ == "__main__":
    main()
