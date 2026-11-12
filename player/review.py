"""Reviewer: keeps long memory short and true. Objectives only from quoted game text, old journal turned into lessons, lessons carried across runs.
Code decides when it runs (fixed triggers) and checks every quote; the model only proposes.
  python -m player.review check RUN_FOLDER   ->  .tmp/v2/s6/review.json"""
import json
import re
import sys
from pathlib import Path

from player.teacher import _ask

EVERY, MAX_OPEN, MIN_QUOTE, LESSON_CAP, KEEP = 25, 3, 8, 200, 6  # decisions between reviews; open objectives; shortest quote kept; lesson length; journal lines the card always shows
SCHEMA = {"type": "object", "required": ["new", "closed"], "properties": {
    "new": {"type": "array", "maxItems": MAX_OPEN, "items": {"type": "object", "required": ["text", "quote"], "properties": {"text": {"type": "string"}, "quote": {"type": "string"}}}},
    "closed": {"type": "array", "items": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}, "quote": {"type": "string"}, "fact": {"type": "string"}}}}}}


def _norm(t): return " ".join(str(t).split())


def _found(quote, texts):
    """Index of the first text holding the quote (whitespace-normalised), or -1."""
    q = _norm(quote)
    return next((i for i, t in enumerate(texts) if len(q) >= MIN_QUOTE and q in _norm(t)), -1)


def objectives(model, texts, journal, current=(), facts=(), log=None):
    """The objective list after one reviewer call. `current`: earlier objectives {id, text, quote, step, status, idx}; `facts`: measured facts that happened ("entered X").
    A new objective is kept only when its quote is verbatim in `texts`; one closes only on a quote found in a later text or on a named fact from `facts`."""
    objs, log = [dict(o) for o in current], log or (lambda *a, **k: None)
    user = "\n".join(["Game text read so far (newest last):", *(f'- "{_norm(t)[:200]}"' for t in texts[-12:]), "Objectives now:",
                      *(f'{o["id"]} [{o["status"]}] {o["text"]}' for o in objs), "Measured facts: " + "; ".join(facts or ("none",)), "Recent decisions:", *journal])
    data = _ask(model, "review", ("You keep a game player's objectives. Propose up to 3 open objectives: things the game text itself tells the player to do or find (not questions or menu prompts), each with 'quote': an exact span copied from the game text above. "
                                  "Close an objective (list its id under 'closed') only with a later game-text 'quote' showing it done, or a 'fact' copied from the measured facts."), user, [], SCHEMA) or {}
    for c in data.get("closed") or []:
        o = next((o for o in objs if isinstance(c, dict) and o["id"] == c.get("id") and o["status"] == "open"), None)
        if not o: continue
        i = _found(c.get("quote", ""), texts)
        if i > o["idx"]: o.update(status="closed", closed_by={"quote": _norm(c["quote"])})
        elif c.get("fact") in facts: o.update(status="closed", closed_by={"fact": c["fact"]})
        else: log("rejected_close", id=o["id"], quote=c.get("quote"), fact=c.get("fact"))
    for n in data.get("new") or []:
        if not isinstance(n, dict) or not isinstance(n.get("text"), str) or sum(o["status"] == "open" for o in objs) >= MAX_OPEN: continue
        i = _found(n.get("quote", ""), texts)
        if any(o["quote"] == _norm(n.get("quote", "")) for o in objs): continue  # already an objective
        if i < 0: log("dropped", text=n.get("text"), quote=n.get("quote")); continue
        objs.append({"id": f"O{len(objs) + 1}", "text": n["text"][:120], "quote": _norm(n["quote"]), "step": len(texts), "status": "open", "idx": i})
    return objs


def compress(model, journal, cap, covered=0):
    """One lesson line (<= 200 chars) from the journal entries older than the last KEEP that `covered` entries do not already cover, when their lines exceed `cap` characters.
    Returns (lesson or None, new covered). The journal file is never changed."""
    old = journal.lines(len(journal.entries))[covered:max(len(journal.entries) - KEEP, covered)]
    if sum(map(len, old)) <= cap: return None, covered
    data = _ask(model, "review", "Write one short lesson (a sentence) the player should remember from these past decisions.", "\n".join(old), [],
                {"type": "object", "required": ["lesson"], "properties": {"lesson": {"type": "string"}}}) or {}
    text = data.get("lesson")
    return (_norm(text)[:LESSON_CAP], covered + len(old)) if isinstance(text, str) and text.strip() else (None, covered)


def rows(path):
    p = Path(path)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def _live(path):
    stale = {r["id"] for r in rows(path) if r.get("stale")}
    return [r for r in rows(path) if "text" in r and r["id"] not in stale]


def lessons(path) -> list[str]:
    """The last 5 lessons of earlier runs that are not marked stale."""
    return [r["text"] for r in _live(path)[-5:]]


class Reviewer:
    """Run-side state: triggers, objectives, lessons. One reviewer call per decision at most."""
    def __init__(self, folder, store, run):
        self.folder, self.store, self.run = Path(folder), Path(store), run
        self.objs, self.mine, self.covered, self.regions, self.areas, self.facts, self.last = [], [], 0, set(), set(), [], 0
        self.earlier = _live(self.store)[-5:]
        self.shown = [{"id": r["id"], "text": r["text"], "earlier": True} for r in self.earlier]
    def _log(self, kind, **row):
        with (self.folder / "review.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": self.last, "kind": kind, **row}, ensure_ascii=False) + "\n")
    def _append(self, row):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        with self.store.open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
    def trigger(self, s, stalled):
        """Why the reviewer is due this decision, or None: a measured event only, never anything the model wrote."""
        region, why = s.map.area and s.map.region(), None
        if region and region not in self.regions: self.regions.add(region); self.facts.append(f"entered {region}"); why = "new_region"
        if s.map.area and s.map.area not in self.areas:
            self.areas.add(s.map.area); why = why or ("new_area" if len(self.areas) > 1 else None)
        return why or ("stalled" if stalled else "every_25" if s.step % EVERY == 0 else None)
    def step(self, model, s, stalled=False):
        """Called once per decision, after the journal closed. Runs the reviewer if due, else compresses the journal when it is long (never both: one call per decision)."""
        self.last = s.step; why = self.trigger(s, stalled)
        if why:
            self.objs = objectives(model, s.texts, s.journal.lines(KEEP), self.objs, self.facts, self._log); self._log("review", why=why)
        else:
            text, self.covered = compress(model, s.journal, 1500, self.covered)
            if text:
                row = {"id": f"L{self.run}.{s.step}", "text": text, "run": self.run, "step": s.step, "source": "guess"}
                self.mine.append(row); self._append(row); self.shown.append({"id": row["id"], "text": text, "earlier": False})
        for line in s.journal.entries[-1:]:  # a lesson cited in a note whose expectation failed is stale
            if line.get("wake") == "expectation_failed":
                for l in self.shown:
                    if re.search(re.escape(l["id"]) + r"(?![\w.])", line.get("note", "")): self.shown.remove(l); self._append({"id": l["id"], "stale": True, "run": self.run, "step": s.step})
        s.objectives, s.lessons = [o for o in self.objs if o["status"] == "open"], self.shown[-3:]
    def quests(self): return [{k: o.get(k) for k in ("id", "text", "status", "quote", "closed_by") if k in o} for o in self.objs]


def check(run, out=Path(".tmp/v2/s6/review.json")):
    """Report on a run folder: biggest card journal section, every objective with its quote check and closing evidence, reviewer calls per decision."""
    run = Path(run); texts = [_norm(r) for r in _texts(run)]
    entries = rows(run / "memory" / "journal.jsonl")
    sizes = [sum(len(l[:170]) for l in _lines(entries[:k])) for k in range(1, len(entries) + 1)]
    quests = json.loads((run / "memory" / "notebook.json").read_text(encoding="utf-8")).get("quests", []) if (run / "memory" / "notebook.json").exists() else []
    objs = [{**q, "quote_in_texts": any(_norm(q.get("quote", "")) in t for t in texts) and bool(q.get("quote")),
             "closing_evidence_ok": q.get("status") != "closed" or bool(q.get("closed_by") and (q["closed_by"].get("fact") or any(_norm(q["closed_by"].get("quote", "")) in t for t in texts)))} for q in quests]
    calls = rows(run / "calls.jsonl"); decisions = len(rows(run / "trace.jsonl")) or 1
    per_step = {}
    for c in calls:
        if c.get("role") == "review": per_step[c.get("step")] = per_step.get(c.get("step"), 0) + 1
    report = {"largest_card_journal_chars": max(sizes, default=0), "objectives": objs, "reviewer_calls": sum(per_step.values()), "max_reviewer_calls_in_one_decision": max(per_step.values(), default=0),
              "reviewer_calls_per_decision": round(sum(per_step.values()) / decisions, 3), "decisions": decisions,
              "pass": max(sizes, default=0) <= 1500 and all(o["closing_evidence_ok"] for o in objs) and all(o["quote_in_texts"] for o in objs if o.get("status") == "open")}
    out = Path(out); out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def _lines(entries):
    """Journal.lines(6) over the given entries, without the class (a run folder may hold only the jsonl)."""
    out = []
    for e in entries[-KEEP:]:
        got = f"{', '.join(e['effects'])} ({e['wake']})." if "wake" in e else "nothing yet."
        out.append(f"#{e['n']} {e['option'][:90]}. Expected: {e['expect']}. Got: {got}")
    return out


def _texts(run):
    """Texts the game showed this run: the run's recorded text file (texts.jsonl) when the runner wrote one."""
    return [r["text"] for r in rows(run / "memory" / "texts.jsonl")]


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "check": print(json.dumps(check(sys.argv[2]), ensure_ascii=False, indent=1))
    else: raise SystemExit("usage: python -m player.review check RUN_FOLDER")
