"""Reviewer: leads. A lead is an instruction the game gave, quoted verbatim, tied to where it was read and (by shared name words) to a place the player can walk to.
Code decides when the reviewer runs (a dialogue closed back to the world with text not read before) and checks every quote; the model only proposes.
  python -m player.review check RUN_FOLDER   ->  .tmp/v3/p3/review.json"""
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

from player.know import resolve
from player.teacher import _ask

MAX_OPEN, MIN_QUOTE, KEEP = 3, 8, 6  # live instructions; shortest quote kept; journal lines the card always shows
SORTS = ("instruction", "information", "flavour")
LIVE = ("open", "reached")
COMPASS_WORDS = {"north": "UP", "south": "DOWN", "east": "RIGHT", "west": "LEFT", "up": "UP", "down": "DOWN"}
SCHEMA = {"type": "object", "required": ["new"], "properties": {
    "new": {"type": "array", "maxItems": MAX_OPEN, "items": {"type": "object", "required": ["quote", "target", "sort"], "properties": {
        "quote": {"type": "string"}, "target": {"type": "string"}, "sort": {"type": "string", "enum": list(SORTS)}}}}}}

PEOPLE = {"type": "string", "enum": ["person", "place", "object"]}
SCHEMA["properties"].update({"speaker": {"type": "string"}, "goal": {"type": "string"},
    "facts": {"type": "array", "maxItems": 3, "items": {"type": "object", "required": ["subject", "relation", "object", "quote"], "properties": {
        "subject": {"type": "string"}, "subject_kind": PEOPLE, "relation": {"type": "string"}, "object": {"type": "string"}, "object_kind": PEOPLE, "quote": {"type": "string"}}}},
    "guesses": {"type": "array", "maxItems": 2, "items": {"type": "object", "required": ["record", "probably"], "properties": {"record": {"type": "string"}, "probably": {"type": "string"}}}}})

STEP_SCHEMA = {"type": "object", "required": ["stuck_because", "try"], "properties": {"stuck_because": {"type": "string"}, "try": {"type": "array", "maxItems": 3, "items": {"type": "integer"}}}}


def _norm(t): return " ".join(str(t).split())


def _found(quote, texts):
    """Index of the first text holding the quote (whitespace-normalised), or -1."""
    q = _norm(quote)
    if q.count("?") * 2 > len(q): return -1  # mostly '?': text the letter table could not read, nothing to quote
    return next((i for i, t in enumerate(texts) if len(q) >= MIN_QUOTE and q in _norm(t)), -1)


def _letters(t): return "".join(c for c in str(t).lower() if c.isalpha())
def okname(n): return len(_letters(n)) >= 3 and all(c.isalpha() or c in " ." for c in str(n))  # a name: letters, spaces and dots only, 3 or more letters


def isname(n, quote="", typed=()):
    """The name rule of the records: letters, spaces and dots, 3 or more letters, in capitals, inside the quote (when given); the player's own typed name is no target."""
    n = str(n)
    return okname(n) and n == n.upper() and (not quote or n in quote) and _letters(n) not in {_letters(x) for x in typed}


def _words(t): return re.findall(r"[^\W\d_]{3,}", str(t).upper())  # upper case, punctuation dropped, 3+ letters


def _again(o, s):
    """The lead's text was read again after the lead was made (here or by an OCR variant): the thing it points at was already done."""
    q = _letters(o["quote"])
    return bool(q) and (any(q in _letters(t) for t in s.texts[o["idx"] + 1:]) or any(q in _letters(t) for n, t in s.reread if n > o["born"]))


def _garbled(t): return t.count("?") > 0.4 * max(len(t), 1)  # text the letter table could not read


def propose(model, texts, new, current, journal, log=None, records=(), extra=None):
    """The leads one reviewer call proposes, kept only when the quote is verbatim in `texts`, readable, holds its target and is not a lead already: [{quote, target, sort, idx}].
    The same call may name the speaker, state facts and guess who an unnamed record is (`records`: its lines); what survives the checks is put in `extra`: speaker, facts (quote found in the
    text, subject and object inside the quote), guesses."""
    log = log or (lambda *a, **k: None)
    user = "\n".join(["New game text (newest last):", *(f'- "{_norm(t)[:200]}"' for t in new[-6:]), "Leads now:", *(f'{o["id"]} [{o["status"]}] {o["quote"]}' for o in current), "Last 3 texts (for the goal):", *(f'- "{_norm(t)[:200]}"' for t in texts[-3:]), "Recent decisions:", *journal,
                      *(["Unnamed records:", *records] if records else [])])
    data = _ask(model, "review", ("You keep a game player's leads, from the game text only. For the new text propose up to 3 leads, each with 'quote': an exact span copied from the game text; 'target': the name of the person, place or thing "
                                  "the quote points at, copied from the quote ('' if none); 'sort': 'instruction' (the game tells the player to go somewhere or do something), 'information' (a fact) or 'flavour' (greeting, joke, menu prompt). "
                                  "Also 'goal': what the game asks the player to do next, as an instruction ('' if this text asks for nothing, judged from the last 3 texts; a sentence that only reports what happened is not a goal); 'speaker': the name of whoever is talking if the text says it ('' if not); 'facts': up to 3 relations the text states between named people, places or things, each with subject, relation, "
                                  "object and a quote copied exactly; 'guesses': if an unnamed record is probably a named one, its id and the name."), user, [], SCHEMA) or {}
    if extra is not None:
        low = " ".join(_norm(t) for t in texts).lower(); facts = []
        for f in data.get("facts") or []:
            if isinstance(f, dict) and all(isinstance(f.get(k), str) and f[k].strip() for k in ("subject", "relation", "object", "quote")) and (i := _found(f["quote"], texts)) >= 0 and not _garbled(f["quote"]) and all(_norm(f[k]).lower() in _norm(texts[i]).lower() for k in ("subject", "object")): facts.append({**f, "relation": _norm(f["relation"])[:30]})
            else: log("dropped", fact=f)
        sp, g = data.get("speaker"), data.get("goal")
        extra.update(goal=_norm(g).strip(" '\"`")[:150] if isinstance(g, str) else "", speaker=sp if isinstance(sp, str) and sp.strip() and _norm(sp).lower() in low else "", facts=facts[:3],
                     guesses=[g for g in data.get("guesses") or [] if isinstance(g, dict) and isinstance(g.get("record"), str) and isinstance(g.get("probably"), str)][:2])
    out = []
    for n in data.get("new") or []:
        if not isinstance(n, dict) or not isinstance(n.get("quote"), str): continue
        q, t, i = _norm(n["quote"]), _norm(n.get("target") or ""), _found(n["quote"], texts)
        if i < 0 or _garbled(q) or (t and t.lower() not in q.lower()): log("dropped", quote=n.get("quote"), target=n.get("target")); continue
        if any(o["quote"] == q for o in [*current, *out]): continue
        out.append({"quote": q, "target": t, "sort": n.get("sort") if n.get("sort") in SORTS else "flavour", "idx": i})
    return out


def rows(path):
    p = Path(path)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


class Reviewer:
    """Run-side state: the leads, saved to memory/leads.json every decision. One reviewer call per decision at most."""
    def __init__(self, folder, run):
        self.folder, self.run, self.last, self.seen, self.region, self.plans = Path(folder), run, 0, 0, None, []
        self.file = self.folder / "memory" / "leads.json"; self.records = None  # records: player.records.Records, set by the runner
        self.goalfile = self.folder / "memory" / "goal.json"; g = json.loads(self.goalfile.read_text(encoding="utf-8")) if self.goalfile.exists() else {}
        self.goal, self.goal_at = g.get("goal", ""), (g["step"], g["area"]) if "step" in g else None  # the last non-empty goal the reviewer gave, and the decision and area it was read in
        self.leads = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else []
    def _log(self, kind, **row):
        with (self.folder / "review.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": self.last, "kind": kind, **row}, ensure_ascii=False) + "\n")
    def _open(self): return [l for l in self.leads if l["status"] in LIVE and l["sort"] in SORTS[:2]]
    def live(self, typed=()):
        """The leads the card shows: open, an instruction or information, with a target that follows the name rule and a quote of 3 or more words. The rest stay in the file."""
        return [l for l in self._open() if isname(l["target"], l["quote"], typed) and len(l["quote"].split()) >= 3]
    def told(self, typed=()):
        """Quotes of the open instructions `live` leaves off because they name no target ("It's time to go!"), oldest first: the card still says what the game told the player."""
        shown = {id(l) for l in self.live(typed)}
        return [l["quote"] for l in self._open() if l.get("sort") == "instruction" and id(l) not in shown]
    def goal_line(self, s):
        """The goal with where and how many decisions ago the game's text gave it; once the player is in another area it says the goal may be done."""
        if not self.goal or self.goal_at is None: return self.goal
        step, area = self.goal_at
        gone = f"; you have left {area} since: it may be done" if area and s.map.area != area else ""
        return f"{self.goal} (read {s.step - step} decisions ago{f' in {area}' if area else ''}{gone})"
    def use(self, option, step):
        """The decider picked (or a standing order carried on) a lead's destination."""
        for l in self.leads:
            if l["id"] == getattr(option.target, "lead", None): l["used"] = step
    def add(self, s, p):
        live = [l for l in self._open() if l["sort"] == "instruction"]
        if p["sort"] == "instruction" and len(live) >= MAX_OPEN:  # cannot jam: a reached lead goes first, else the stalest
            old = min((l for l in live if l["status"] == "reached"), key=lambda l: l["step"], default=None) or min(live, key=lambda l: (l["used"], l["step"]))
            old.update(status="stale", evidence={"replaced_by": f"L{len(self.leads) + 1}", "step": s.step})
        q = p["quote"]; w = next(((a, list(pos), f) for t, a, pos, f in reversed(s.text_places) if q in _norm(t)), None)
        e = w and s.map.edges.get((w[0], tuple(w[1]), w[2]))
        self.leads.append({"id": f"L{len(self.leads) + 1}", "quote": q, "where": w and {"area": w[0], "pos": w[1], "facing": w[2]}, "step": s.step, "target": p["target"], "sort": p["sort"],
                           "status": "open", "used": 0, "idx": p["idx"], "born": s.step, "said": e.said if e else ""})
        if self.records: self.records.lead(self.leads[-1], s.step)
    def close(self, l, s, **evidence): l.update(status="closed", evidence={**evidence, "step": s.step})
    def update(self, s):
        """The measured checks, no call: read again, the source says something else, the region entered, the matched place reached."""
        region = s.map.area and s.map.region()
        entered = region if region and region != self.region else None
        if region: self.region = region
        for l in self._open():
            e = l["where"] and s.map.edges.get((l["where"]["area"], tuple(l["where"]["pos"]), l["where"]["facing"]))
            if _again(l, s): self.close(l, s, again=True)
            elif e and l["said"] and e.said and _letters(e.said) != _letters(l["said"]): self.close(l, s, said=e.said, was=l["said"])
            elif entered and l["target"] and set(_words(l["target"])) <= set(_words(entered)): self.close(l, s, entered=entered)
            elif l["status"] == "open" and (m := resolve(l, s)[0]) and s.map.area == m.area and (m.pos is None or m.steps <= 1):  # the records' target is here, or next to the player
                l.update(status="reached", reached={"area": m.area, "pos": m.pos, "step": s.step})
    def step(self, model, s, fought=False):
        """Called once per decision, after the journal closed. Runs the reviewer when a dialogue closed back to the world with text not read before (battle text is skipped)."""
        self.last = s.step; fresh = s.texts[self.seen:]
        battle = fought or s.layouts.get(s.view.layout) == "battle" or any(r.owner == "enemy" for r in s.readings)
        if battle: self.seen = len(s.texts)  # a battle that ends inside one decision still lets its last lines through; skip by text source if that shows up
        elif fresh and (s.view.layout == "open" or s.layouts.get(s.view.layout) == "world"):
            self.seen = len(s.texts)
            extra = {}
            for p in propose(model, s.texts, fresh, self.leads, s.journal.lines(KEEP), self._log, self.records.unnamed() if self.records else (), extra): self.add(s, p)
            if self.records: self.records.learn(s, extra)
            if extra.get("goal"): self.goal, self.goal_at = extra["goal"], (s.step, s.map.area); self.goalfile.parent.mkdir(parents=True, exist_ok=True); self.goalfile.write_text(json.dumps({"goal": self.goal, "step": s.step, "area": s.map.area}, ensure_ascii=False), encoding="utf-8")
            self._log("review", why="new_text", leads=len(self.leads))
        self.update(s)
        if getattr(s, "quests", False): s.objectives, s.story = [], ""  # one directive source when quests are on: the quest log, not the reviewer (Part B5)
        else: s.objectives, s.story = self.live(getattr(s, "typed", ())), self.goal_line(s)
        s.told = [] if getattr(s, "quests", False) else self.told(getattr(s, "typed", ()))
        self.file.parent.mkdir(parents=True, exist_ok=True); self.file.write_text(json.dumps(self.leads, ensure_ascii=False), encoding="utf-8")
    def stepback(self, model, s, items):
        """12 decisions with nothing new: one call. `items`: the untested list [(kind, text, target, source)]. The reply is {"stuck_because", "try": [numbers]}; the picked items become
        s.plan, the first options on the card. Earlier plans and what they gave are shown; items already tried are never on the list."""
        picks, rows_, self.last = s.journal.picks(), {}, s.step
        for e in s.journal.entries:
            if e.get("key"): rows_[e["key"]] = e["option"][:70]
        tried = [f"{rows_[k]}: {len(p)}x, {sum(bool(x) for x in p)} gave something new" for k, p in sorted(picks.items(), key=lambda kp: -len(kp[1]))[:8]]
        past = [f'step {p["step"]}: "{p["why"]}" -> ' + "; ".join(f'{x} ' + ("gave something new" if any(picks.get(k, [])) else "nothing new" if k in picks else "not tried") for x, k in p["items"]) for p in self.plans[-2:]]
        user = "\n".join([f"Where: {(s.map.area and s.map.region()) or s.map.area}", "Open leads:", *([f'{o["id"]} {o["quote"][:100]}' for o in self.live()] or ["none"]),
                          "Tried (all areas, most picked first):", *(tried or ["nothing"]), *(["Earlier plans:", *past] if past else []),
                          f"The last {s.journal.dry()} decisions gave nothing new. Untested:", *(f"{i}. {t[1][:150]}" for i, t in enumerate(items, 1))])
        data = _ask(model, "review", "You advise a game player that is stuck. Say in one sentence why, and choose up to 3 numbers from the untested list to try next, the most promising first.", user, [], STEP_SCHEMA) or {}
        chosen = [items[i - 1] for i in dict.fromkeys(data.get("try") or []) if isinstance(i, int) and 1 <= i <= len(items)][:3]
        why = str(data.get("stuck_because") or "")[:200]
        self._log("stepback", dry=s.journal.dry(), untested=len(items), why=why, chosen=[t[1] for t in chosen])
        if chosen:
            from player.card import okey
            self.plans.append({"step": s.step, "why": why, "items": [(t[1][:60], okey(t[0], t[2], s)) for t in chosen]})
            s.plan = SimpleNamespace(why=why, items=chosen, where=(s.map.area, s.view.layout))
    def quests(self): return [{"id": l["id"], "text": l["quote"], "status": l["status"], "sort": l["sort"], "quote": l["quote"], **({"closed_by": l["evidence"]} if "evidence" in l else {})} for l in self.leads]


def check(run, out=Path(".tmp/v3/p3/review.json")):
    """Report on a run folder: biggest card journal section, every lead with its quote check and closing evidence, reviewer calls per decision."""
    run = Path(run); texts = [_norm(r) for r in _texts(run)]
    entries = rows(run / "memory" / "journal.jsonl")
    sizes = [sum(len(l[:170]) for l in _lines(entries[:k])) for k in range(1, len(entries) + 1)]
    f = run / "memory" / "leads.json"
    leads = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    out_leads = [{"id": q["id"], "quote": q["quote"], "sort": q["sort"], "status": q["status"], "target": q["target"], "where": q["where"], "evidence": q.get("evidence"),
                  "quote_in_texts": bool(q["quote"]) and any(_norm(q["quote"]) in t for t in texts),
                  "closing_evidence_ok": q["status"] != "closed" or bool(q.get("evidence") and any(k in q["evidence"] for k in ("again", "said", "entered")))} for q in leads]
    calls = rows(run / "calls.jsonl"); decisions = len(rows(run / "trace.jsonl")) or 1
    per_step = {}
    for c in calls:
        if c.get("role") == "review": per_step[c.get("step")] = per_step.get(c.get("step"), 0) + 1
    n = sum(per_step.values())
    report = {"largest_card_journal_chars": max(sizes, default=0), "leads": out_leads, "reviewer_calls": n, "max_reviewer_calls_in_one_decision": max(per_step.values(), default=0),
              "reviewer_calls_per_decision": round(n / decisions, 3), "decisions": decisions,
              "pass": max(sizes, default=0) <= 1500 and all(o["closing_evidence_ok"] for o in out_leads) and all(o["quote_in_texts"] for o in out_leads if o["status"] in LIVE) and n / decisions <= 0.10}
    out = Path(out); out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def _lines(entries):
    """Journal.lines(6) over the given entries, without the class (a run folder may hold only the jsonl)."""
    out = []
    for e in entries[-KEEP:]:
        got = f"{', '.join(e['effects'])} ({e['wake']})." if "wake" in e else "nothing yet."
        out.append(f"#{e['n']} {e['option'][:90]}. Got: {got}")
    return out


def _texts(run):
    """Texts the game showed this run: the run's recorded text file (texts.jsonl) when the runner wrote one."""
    return [r["text"] for r in rows(run / "memory" / "texts.jsonl")]


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "check": print(json.dumps(check(sys.argv[2]), ensure_ascii=False, indent=1))
    else: raise SystemExit("usage: python -m player.review check RUN_FOLDER")
