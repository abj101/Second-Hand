"""Card check set: ask the local model each recorded card a few times and print how often it picks an acceptable option.
Usage: python scripts/check_cards.py [--asks 5] [--model gemma4:e4b-it-q4_K_M] [--out file.json]. No emulator; needs Ollama."""
import argparse, json, re
from collections import Counter
from pathlib import Path

from agent.model import Ollama
from player import decide

SET = Path(__file__).resolve().parents[1] / "tests" / "player" / "fixtures" / "card_set.json"


def run(model, asks=5, cards=None):
    """Per-card list of picks (None = no valid reply) for every card in the set."""
    cards = cards or json.loads(SET.read_text(encoding="utf-8"))
    out = []
    for c in cards:
        n = len(re.findall(r"^\d+\. ", c["card"].split("\nOptions:\n")[1], re.M))
        picks = [(d.do if (d := decide.decide(model, c["card"], n)) else None) for _ in range(asks)]
        out.append({"id": c["id"], "rule": c["rule"], "accept": c["accept"], "picks": picks, "hits": sum(p in c["accept"] for p in picks)})
    return out


def summary(rows):
    asks = sum(len(r["picks"]) for r in rows)
    by = Counter(); tot = Counter()
    for r in rows: by[r["rule"]] += r["hits"]; tot[r["rule"]] += len(r["picks"])
    return {"hit_rate": sum(r["hits"] for r in rows) / asks, "by_rule": {k: round(by[k] / tot[k], 2) for k in tot}}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--asks", type=int, default=5); ap.add_argument("--model", default="gemma4:e4b-it-q4_K_M"); ap.add_argument("--out")
    a = ap.parse_args()
    rows = run(Ollama(a.model), a.asks)
    for r in rows: print(f"{r['id']:34} {r['rule']:5} {r['hits']}/{len(r['picks'])} picks {r['picks']} accept {r['accept']}")
    s = summary(rows); print(json.dumps(s))
    if a.out: Path(a.out).write_text(json.dumps({"rows": rows, **s}), encoding="utf-8")
