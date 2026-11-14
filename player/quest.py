"""Quests: what the game asked for, in the player's own words, changed by code.

Two calls per event, both without thinking. The first reads what the game just said and gives each thing it asks for, with the words that show it; the
second asks, for each active quest, whether what it asked for has now happened. Code does the rest: a want whose words are not in the text is refused, a
want that repeats a quest adds evidence to it, a close needs a quote, and the focus is the quest with the newest evidence. No call picks an option.
"""
import json
import time
from pathlib import Path

from bench.executor import DELTA
from player.card import Dest, okey
from player.review import _letters, _norm

SHOW, SAID_CAP = 5, 400  # the active quests the packet lists; the characters of one record it keeps
FACE = ("thing", "talk", "exit", "place")  # the options that name a destination: things, people, ways out, places


WANTS = ("You are the player of a game; text that names you is about you. Read what the game just said. If it wants you to do something next — asked, "
         "told, offered, invited, a question to answer, or a person or place you are pointed to — give each one with the words that show it. If it only "
         "describes, jokes, or reports something already done, give none.")
DONE = ("For each quest listed, has what it asked for now happened — done, got, reached or chosen — according to what the game just said or where you "
        "arrived? Quote the game's words that show it, or leave the quote empty.")


def schema_wants():
    """The wants call: what it understood, and each thing the game asked for."""
    return {"type": "object", "required": ["understood", "wants"], "properties": {
        "understood": {"type": "string"},
        "wants": {"type": "array", "items": {"type": "object", "required": ["quote", "objective"], "properties": {
            "quote": {"type": "string", "description": "the game's words that show it"},
            "objective": {"type": "string", "description": "one short instruction"}}}}}}


def schema_done(ids):
    """The done call: one key per listed quest, and nothing else."""
    return {"type": "object", "required": list(ids), "properties": {
        k: {"type": "object", "required": ["happened", "quote"], "properties": {
            "happened": {"type": "boolean"}, "quote": {"type": "string", "description": "the game's words that show it, or ''"}}} for k in ids}}


def _in(span, text):
    """The span's letters are in the text's letters (a dropped comma or an unread apostrophe blocks nothing), and it is long enough not to be empty."""
    q = _letters(span)
    return len(q) >= 3 and q in _letters(text)


def own(words, name):
    """The words start with the player's own name and the name is not a vocative (no ',' or '!' after it)."""
    if not name: return False
    w = _norm(words)
    first = next((x for x in w.split() if any(c.isalpha() for c in x)), "")
    if not first or _letters(first).upper() != _letters(name).upper(): return False
    mark = first[len(first.rstrip(",!")):] or w[w.find(first) + len(first):].lstrip()[:1]
    return mark not in (",", "!")


def _place(s, area):
    a = (getattr(s, "map", None) and s.map.areas.get(area)) or None
    return (a and (a.name or a.caption)) or area


def kind_of(ev):
    """The one label the call log gives the merged event: the first thing it carries."""
    if ev.get("dead", 0) >= 2: return "dead"
    if ev.get("refused"): return "refused"
    if ev.get("stuck"): return "stuck"
    if ev.get("arrived"): return "arrival"
    return "text"


def _from(r):
    """Who said a record: its speaker, else how the player met it."""
    if r.get("speaker"): return r["speaker"]
    if r.get("opened_by") == "facing": return "a person you faced" if r.get("faced") == "person" else "a thing you faced"
    if r.get("opened_by") == "walking": return "while you walked"
    return "by itself"


def _at(s, options, area, cell):
    """The key of the option whose destination is `cell` in `area`, or '': the option that reaches it."""
    return next((okey(o.kind, o.target, s) for o in options
                 if o.kind in FACE and isinstance(o.target, Dest) and o.target.area == area
                 and o.target.pos is not None and tuple(o.target.pos) == tuple(cell)), "")


def target_of(s, options, rec):
    """The option a record points at: the cell the player faced, else where the person who spoke was last seen. Nothing is guessed."""
    if rec.get("opened_by") == "facing" and rec.get("faced_cell"):
        if key := _at(s, options, rec.get("area"), rec["faced_cell"]): return key
    who = (rec.get("speaker") or "").strip()
    found = who and getattr(s, "records", None) and s.records.by_name(who)
    if not found: return ""
    area, cell = (found.spot[0], tuple(found.spot[1:])) if found.spot else (found.where_of() or (None, None))
    return _at(s, options, area, cell) if area and cell else ""


class Quests:
    """The quest log, its two packets and its two calls. `folder`: the run's memory/ folder; `goal`: the bench goal, which becomes Q0 when it is not empty."""

    def __init__(self, folder, goal=""):
        self.folder, self.quests = Path(folder), []
        self.file, self.journal = self.folder / "quests.json", self.folder.parent / "quests.jsonl"
        if self.file.exists():
            try: self.quests = json.loads(self.file.read_text(encoding="utf-8"))
            except (OSError, ValueError): self.quests = []
        if not self.quests and goal:  # the goal is a quest only when it names something to do: a vague one leaves nothing to add or close
            self.quests = [{"id": "Q0", "objective": goal, "words": "", "target": "", "status": "active", "born": 0, "step": 0}]

    def save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(self.quests, ensure_ascii=False), encoding="utf-8")

    # ---- the log's own words ----
    def active(self): return [q for q in self.quests if q["status"] == "active"]

    def focus(self):
        """The active quest with the newest evidence (added, evidenced, or given at start); ties to the newest quest."""
        live = self.active()
        return max(live, key=lambda q: (q.get("step") or 0, q.get("born") or 0, self.quests.index(q))) if live else None

    def line(self, q):
        """One quest line: our own words in no quote marks, only the game's."""
        return f'{q["id"]} [{q["status"]}] {q["objective"]} ' + (f'(heard: {q["words"]})' if q.get("words") else "(given at start)")

    def shown(self):
        """The active quests the packet lists: the newest evidence first, SHOW at most."""
        return sorted(self.active(), key=lambda q: (q.get("step") or 0, q.get("born") or 0), reverse=True)[:SHOW]

    def focus_line(self): return self.line(q) if (q := self.focus()) else ""

    def others_line(self):
        rest = [q for q in self.active() if q is not self.focus()]
        return "Other quests: " + "; ".join(f'{q["objective"]} ({q["id"]})' for q in rest) if rest else ""

    def goal_key(self):
        """The key of the option the focus quest points at, so the card can say which option serves it."""
        return (self.focus() or {}).get("target") or ""

    # ---- the packet ----
    def packet(self, s, ev):
        """Plain lines: who the player is, what the game said and who said it, where it arrived, and the quests it can see. Nothing else."""
        said = ev.get("said") or []
        lines = [f"You are {getattr(s, 'name', '') or 'the player'}."]
        lines += ["The game said:", *[f'- [{_from(r)}] "{_norm(r.get("text"))[:SAID_CAP]}"' for r in said]] if said else ["The game said: nothing new"]
        if ev.get("arrived"): lines += [f"Arrived: {_place(s, ev['arrived'])}"]
        lines += ["Your quests:", *[f"- {self.line(q)}" for q in self.shown()]] if self.shown() else ["Your quests: none"]
        return "\n".join(lines)

    # ---- the calls ----
    def ask(self, model, system, packet, schema):
        """One call. Thinking stays off: the question is the reasoning."""
        started = time.perf_counter()
        data = model.ask(system, packet, [], schema, role="quest").data
        return (data if isinstance(data, dict) else None), round(time.perf_counter() - started, 2)

    def ask_done(self, model, packet):
        """({id: {happened, quote}}, seconds, calls) over the quests the packet lists: one call, every quest in it."""
        data, secs = self.ask(model, DONE, packet, schema_done([q["id"] for q in self.shown()]))
        return (data or {}), secs, 1

    def step(self, model, s, ev, options=()):
        """One event: the packet, the wants call, the done call, the code's verdicts. Returns the row it logs to quests.jsonl."""
        packet, said, seconds, calls = self.packet(s, ev), ev.get("said") or [], 0.0, 0
        row = {"packet": packet, "wants": None, "done": None, "added": [], "evidence": [], "rejected": [], "closed": []}
        if said:
            data, seconds = self.ask(model, WANTS, packet, schema_wants())
            added, evidence, rejected = self.apply_wants(data, ev, s, options)
            row.update(wants=data, added=added, evidence=evidence, rejected=rejected); calls += 1
        if (said or ev.get("arrived")) and self.active():
            data, more, asked = self.ask_done(model, packet)
            row.update(done=data, closed=self.apply_done(data, ev, s)); seconds += more; calls += asked
        row.update(seconds=round(seconds, 2), calls=calls)
        self._append({"step": s.step, "event": kind_of(ev), **row, "focus": (self.focus() or {}).get("id")})
        self.save()
        return row

    def _append(self, row):
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        with self.journal.open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ---- the code rules ----
    def apply_wants(self, data, ev, s, options=()):
        """(added, evidence, rejected): a want whose words repeat a quest is evidence on it, else a new quest. Nothing is ever dropped."""
        said = ev.get("said") or []
        text = " ".join(str(r.get("text") or "") for r in said)
        added, evidence, rejected = [], [], []
        for w in (data or {}).get("wants") or []:
            if not isinstance(w, dict): continue
            quote = _norm(w.get("quote") or "")
            if not _in(quote, text): rejected.append({"quote": quote, "why": "not in what the game said"}); continue
            if own(quote, getattr(s, "name", "")): rejected.append({"quote": quote, "why": "the player's own action"}); continue
            rec = next((r for r in said if _in(quote, r.get("text") or "")), None) or {}
            target = target_of(s, options, rec)
            rep = next((q for q in self.quests if _in(quote, q.get("words") or "") or _in(q.get("words") or "", quote)), None)
            if rep:
                rep.update(words=quote, step=s.step, target=target or rep.get("target") or "")
                evidence.append(rep["id"]); continue
            obj = _norm(w.get("objective") or "")[:120]
            if not obj: rejected.append({"quote": quote, "why": "no objective"}); continue
            self.quests.append({"id": f"Q{len(self.quests)}", "objective": obj, "words": quote, "target": target,
                                "status": "active", "born": s.step, "step": s.step})
            added.append(self.quests[-1]["id"])
        return added, evidence, rejected

    def apply_done(self, data, ev, s):
        """The ids closed: `happened`, with its quote in what the game said, or the quote equal to the arrival's own name. Nothing else closes."""
        text = " ".join(str(r.get("text") or "") for r in ev.get("said") or [])
        arrival = _place(s, ev["arrived"]) if ev.get("arrived") else ""
        closed = []
        for qid, d in (data or {}).items():
            q = next((x for x in self.quests if x["id"] == qid), None)
            if q is None or q["status"] != "active" or not isinstance(d, dict) or not d.get("happened"): continue
            quote = _norm(d.get("quote") or "")
            if _in(quote, text) or (arrival and _letters(quote) and _letters(quote) == _letters(arrival)):
                q.update(status="done", closed_at=s.step); closed.append(qid)
        return closed
