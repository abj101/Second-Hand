"""Quests: what the game asked for, in the player's own words, changed at most once per event.

Code decides when the call runs (a text closed, a new place, a refusal, a dead walk twice, a stuck step back) and checks every quote against the event's own text.
The model only proposes: understood, one op, which quest is the focus, and the option to do next. No op means the quest log is unchanged.
This is the one call that thinks (Ollama.ask(think=True)); every other call stays without it.
"""
import json
import time
from pathlib import Path

from player.review import _found, _norm

MAX_ACTIVE, KEEP, STEP_SCHEMA = 5, 6, None
SORTS = ("add", "close", "none")
SCHEMA = {"type": "object", "required": ["understood", "op", "focus", "do", "note"], "properties": {
    "understood": {"type": "string"},
    "op": {"type": "object", "required": ["kind", "id", "objective", "quote"], "properties": {
        "kind": {"type": "string", "enum": list(SORTS)}, "id": {"type": "string"}, "objective": {"type": "string"}, "quote": {"type": "string"}}},
    "focus": {"type": "string"}, "do": {"type": "integer"}, "note": {"type": "string"}}}

SYSTEM = ("You keep a game player's quests, from the game text only. The game has just shown something: say what you understood, then change at most one quest. "
          "op kind 'add' opens a quest: 'objective' is one short instruction, 'quote' is an exact span copied from the text this event showed. "
          "op kind 'close' finishes the quest whose id you give, quoting what finished it (for arriving somewhere, the place name may stand in). "
          "'none' changes nothing, and is right for a sign, a menu prompt, a joke or a fact nobody acted on. "
          "'focus' is the id of the one quest to work on now. 'do' is an option number from the list, the best next step.")

EVENTS = ("text", "arrival", "refused", "dead", "stuck")


class Quests:
    """The quest log, its event detection and the one call. `folder`: the run's memory/ folder."""

    def __init__(self, folder, goal="", log=None):
        self.folder, self.log, self.quests = Path(folder), log or (lambda *a, **k: None), []
        self.file, self.journal = self.folder / "quests.json", self.folder.parent / "quests.jsonl"
        if self.file.exists():
            try: self.quests = json.loads(self.file.read_text(encoding="utf-8"))
            except (OSError, ValueError): self.quests = []
        if not self.quests and goal: self.quests = [{"id": "Q0", "objective": goal, "quote": "told at start", "status": "active", "born": 0}]

    # ---- log ----
    def save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(self.quests, ensure_ascii=False), encoding="utf-8")

    def _append(self, row):
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        with self.journal.open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ---- the log's own words ----
    def active(self): return [q for q in self.quests if q["status"] == "active"]

    def focus(self):
        open_ = self.active()
        return open_[0] if open_ else None

    def line(self, q): return f'{q["id"]} [{q["status"]}] {q["objective"]} — because "{q["quote"]}"'

    def lines(self): return [self.line(q) for q in self.quests]

    def focus_line(self):
        q = self.focus()
        return f'{q["objective"]} — because "{q["quote"]}"' if q else ""

    def others_line(self):
        rest = [q for q in self.active() if q is not self.focus()]
        return "Other quests: " + "; ".join(f'{q["objective"]} ({q["id"]})' for q in rest) if rest else ""

    # ---- events ----
    def event(self, s, *, heard=(), area=None, refused=(), dead=0, stuck=False):
        """The one event this decision follows, or None: a text box closed to the world with text not read before (battle text excluded), arrival in an area not seen before,
        a refusal just marked, a walk ended `nothing moved` twice in a row, or a step back with nothing new."""
        if dead >= 2: return {"kind": "dead", "texts": list(heard[-3:]), "area": area, "refused": list(refused), "dead": dead}
        if refused: return {"kind": "refused", "texts": list(heard[-3:]), "area": area, "refused": list(refused), "dead": dead}
        if stuck: return {"kind": "stuck", "texts": list(heard[-3:]), "area": area, "refused": [], "dead": dead}
        if heard: return {"kind": "text", "texts": list(heard[-3:]), "area": area, "refused": [], "dead": dead}
        return None

    # ---- the packet ----
    def packet(self, s, ev, options, did="", keys=(), then="", shown=()):
        """Plain lines: what was done, what the game showed and where it came from, what happened then, where, the quest log, the last decisions, the options."""
        where = (s.map.region() or s.map.area) if getattr(s, "map", None) and s.map.area else "unknown place"
        lines = ["You did: " + (did or "nothing yet") + (f" (keys: {', '.join(keys)})" if keys else "")]
        lines += ["The game showed:"] + [f'- {_norm(t)[:200]} [{where_from}]' for t, where_from in shown] if shown else ["The game showed: nothing new"]
        lines += [f"Then: {then or 'the screen changed'}"]
        lines += [f"Where: {where}"]
        log = self.lines()
        lines += ["Quests:"] + ([f"- {x}" for x in log] if log else ["- none"])
        lines += ["Last decisions:", *[f"- {x}" for x in s.journal.lines(KEEP)]]
        lines += ["Options:", *[f"{o.n}. {o.text[:200]}" for o in options]]
        return "\n".join(lines)

    # ---- the call ----
    def ask(self, model, packet, problem="", think=True):
        """One call. `think`: the quest call thinks by default; the offline set runs both arms through this same path."""
        user = packet if not problem else packet + "\n" + problem
        started = time.perf_counter()
        reply = model.ask(SYSTEM, user, [], SCHEMA, role="quest", think=think) if _thinks(model) else model.ask(SYSTEM, user, [], SCHEMA, role="quest")
        data = reply.data if isinstance(reply.data, dict) else None
        return data, round(time.perf_counter() - started, 2), reply

    def apply(self, data, ev, s, options):
        """(applied, why, do): the one op this reply asks for, kept only when the quote is in this event's text and the log can take it."""
        n = len(options)
        do = data.get("do") if isinstance(data, dict) else None
        do = do if isinstance(do, int) and not isinstance(do, bool) and 1 <= do <= n else None
        op = (data or {}).get("op") or {}
        kind = op.get("kind") if isinstance(op, dict) else None
        if kind not in ("add", "close"):
            kind = "none"
        else:
            quote = _norm(op.get("quote") or "")
            texts = list(ev.get("texts") or [])
            here = s.map.areas.get(s.map.area) if getattr(s, "map", None) and s.map.area else None
            names = [here.name, here.caption] if here else []
            if _found(quote, texts) < 0 and not (kind == "close" and quote and any(x and _norm(x).lower() in quote.lower() for x in names)):
                return "rejected", "the quote is not in what this event showed", do
            if kind == "add":
                obj = _norm(op.get("objective") or "")[:120]
                if not obj: return "rejected", "no objective", do
                if len(self.active()) >= MAX_ACTIVE:  # drop the oldest quest that is not the focus
                    drop = next((q for q in self.active() if q["id"] != op.get("id")), None)
                    if drop: drop["status"] = "dropped"
                self.quests.append({"id": f"Q{len(self.quests)}", "objective": obj, "quote": quote, "status": "active", "born": s.step})
            else:
                target = next((q for q in self.quests if q["id"] == op.get("id")), None)
                if target is None: return "rejected", "no quest with that id", do
                target["status"] = "done"; target["closed"] = {"quote": quote, "step": s.step}
                getattr(s, "refused", {}).clear()  # closing a quest clears the refusal marks (Part A4)
        focus = next((q for q in self.active() if q["id"] == (data or {}).get("focus")), None)
        if focus is not None:
            self.quests.remove(focus)
            self.quests.insert(next((i for i, q in enumerate(self.quests) if q["status"] == "active"), 0), focus)
        return kind, "", do

    def step(self, model, s, ev, options, packet, retry=None, think=True):
        """One call, one op, one option number. A bad `do` gets the one retry the decider gets; the caller falls back to `decide` after that."""
        data, seconds, _ = self.ask(model, packet, think=think)
        applied, why, do = self.apply(data, ev, s, options)
        if do is None and retry:
            data, more, _ = self.ask(model, packet, f"do must be an option number from 1 to {len(options)}.", think=think)
            applied, why, do = self.apply(data, ev, s, options); seconds += more
        self._append({"step": s.step, "event": ev.get("kind"), "packet": packet, "reply": data, "op": applied,
                      "why": why, "focus": (self.focus() or {}).get("id"), "do": do, "seconds": seconds})
        self.save()
        return do, data, seconds


def _thinks(model):
    """Whether this model accepts `think` (the quest call only; every other call leaves it off)."""
    return "think" in getattr(model.ask, "__code__", type("", (), {"co_varnames": ()})()).co_varnames
