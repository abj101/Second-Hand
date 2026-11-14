"""Offline quest events: the Part B packet and the quest call over texts cut from real runs, no emulator.

  python scripts/quest_events.py [--reps 3] [--arms on off] [--model gemma4:e4b-it-q4_K_M]

Packets come from `scripts/quest_events.json` (cases and chains, expected answers written by hand from the game text) through `player.quest.Quests.packet`,
the same code the live run uses. The model is only asked; nothing here drives the game. RAM is not read.
"""
import argparse, json, statistics, sys, tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.model import Ollama  # noqa: E402
from player.card import Option  # noqa: E402
from player.quest import Quests  # noqa: E402

SPEC = Path(__file__).with_name("quest_events.json")
OUT = Path(".tmp/q1/quest_events.json")
KEYS = ("understood", "op", "focus", "do", "note")


class Stand:
    """The little of `Sensed` the packet and the op check read, filled from one event."""

    def __init__(self, area="a1", step=1):
        self.map = SimpleNamespace(area=area, region=lambda: None, areas={area: SimpleNamespace(name=None, caption=None)})
        self.journal = SimpleNamespace(lines=lambda k=6: [])
        self.step, self.refused = step, {}


def options(case):
    return [Option(n, "press", text, None, "measured") for n, text in enumerate(case.get("options") or [], 1)]


def source(text):
    """Where a page came from: a name before a colon is a person, else a thing the player faced (the live run tags these three ways)."""
    head = str(text).split("\n")[0][:24]
    return "a person you faced" if head.split(":")[0].strip().isupper() and ":" in head else "a thing you faced"


def valid(data):
    return isinstance(data, dict) and all(k in data for k in KEYS) and isinstance(data.get("op"), dict)


def run_case(q, model, case, think, shown_kind=None):
    opts, ev = options(case), {"kind": case["kind"], "texts": list(case.get("texts") or []), "refused": list(case.get("refused") or []), "dead": 0}
    shown = [] if ev["kind"] == "arrival" else [(t, source(t)) for t in ev["texts"]]
    packet = q.packet(Stand(), ev, opts, did="walk south", keys=["DOWN"], shown=shown, then="you were put back where you started" if ev["kind"] == "refused" else "moved on")
    data, seconds, _ = q.ask(model, packet, think=think)
    applied, why, do = q.apply(data, ev, Stand(), opts)
    expect = case["expect"]
    return {"ok": valid(data), "seconds": seconds, "op": applied, "op_right": applied == expect["op"], "add": applied == "add",
            "focus_right": ((q.focus() or {}).get("id") == expect.get("focus")), "picked": do,
            "bad": expect.get("bad") or [], "why": why}


def metrics(rows, chains, arm):
    secs = sorted(r["seconds"] for r in rows)
    p = lambda q: round(secs[min(len(secs) - 1, int(q * len(secs)))], 2) if secs else None
    return {"arm": arm, "n": len(rows), "valid": sum(r["ok"] for r in rows), "valid_share": round(sum(r["ok"] for r in rows) / max(1, len(rows)), 3),
            "p50": p(.5), "p95": p(.95), "op_right": sum(r["op_right"] for r in rows), "op_share": round(sum(r["op_right"] for r in rows) / max(1, len(rows)), 3),
            "junk_adds": sum(1 for r in rows if r["add"] and r["bad"] != "x" and r.get("neg")), "focus_right": sum(r["focus_right"] for r in rows),
            "focus_share": round(sum(r["focus_right"] for r in rows) / max(1, len(rows)), 3),
            "refused_picked": sum(1 for r in rows if r["bad"] and r["picked"] in r["bad"]),
            "chains_drifted": sum(1 for c in chains if c["drift"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3); ap.add_argument("--arms", nargs="+", default=["on", "off"])
    ap.add_argument("--model", default="gemma4:e4b-it-q4_K_M")
    a = ap.parse_args()
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    model = Ollama(a.model)
    out = {}
    with tempfile.TemporaryDirectory() as tmp:
        for arm in a.arms:
            rows, chains = [], []
            for rep in range(a.reps):
                for case in spec["cases"]:
                    q = Quests(Path(tmp) / arm / str(rep) / case["id"], goal=spec["goal"])
                    r = run_case(q, model, case, arm == "on")
                    r["neg"] = case["expect"]["op"] == "none" and not case["expect"].get("bad")
                    rows.append(r)
                    print(json.dumps({"arm": arm, "rep": rep, "case": case["id"], "op": r["op"], "want": case["expect"]["op"],
                                      "do": r["picked"], "ok": r["ok"], "s": r["seconds"]}), flush=True)
                for chain in spec["chains"]:
                    q, last = Quests(Path(tmp) / arm / str(rep) / chain["id"], goal=spec["goal"]), {}
                    for n, ev in enumerate(chain["events"]):
                        last = run_case(q, model, ev, arm == "on")
                        if not last["op_right"]: break
                    junk = len([x for x in q.active() if x["id"] not in ("Q0", chain.get("expect_focus"))])
                    chains.append({"id": chain["id"], "rep": rep, "op_right": last.get("op_right"), "drift": (q.focus() or {}).get("id") != chain["expect_focus"] or junk > 3})
                    print(json.dumps({"arm": arm, "rep": rep, "chain": chain["id"], "op_right": last.get("op_right"), "focus": (q.focus() or {}).get("id")}), flush=True)
            out[arm] = {**metrics(rows, chains, arm), "chains": chains}
    on = out.get("on") or {}
    gate = {"valid": on.get("valid_share", 0) >= .95, "junk": on.get("junk_adds", 99) <= 2, "focus": on.get("focus_share", 0) >= .8}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"gate": gate, "pass": all(gate.values()), **out}, indent=1), encoding="utf-8")
    print(json.dumps({"gate": gate, "pass": all(gate.values()), **{k: {x: v[x] for x in ("valid_share", "p50", "p95", "op_share", "junk_adds", "focus_share", "refused_picked", "chains_drifted")} for k, v in out.items()}}, indent=1))


if __name__ == "__main__": main()
