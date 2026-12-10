"""The slow loop under `--free`. `reflect` is one model call on events: it writes the episode (memory/episodes.jsonl), the goal tree (memory/plan.json) and the notes.
`Reflector` runs each decision: the done-tests are checked in code, reflect runs when one of its triggers is on, and the decision's `for` and `check` are applied after it."""
import json
import re
from pathlib import Path

from player import notes
from player.decide import game_brief
from player.review import _found
from player.teacher import _ask

STALL, ROLL, NOGAIN = 6, 8, 3  # decisions the same step stays doing with nothing new; action lines not yet summarised; decisions with no "for" and nothing new
PLAN, EPISODES = "plan.json", "episodes.jsonl"
STATUSES = ("todo", "doing", "done", "failed", "blocked")
MARKS = {"doing": "> ", "done": "x ", "failed": "! ", "blocked": "~ "}
MAX_NOTES = 12
EDGES = {"north": "UP", "south": "DOWN", "west": "LEFT", "east": "RIGHT"}  # a done edge's side -> the map's bearing name
EVENT = {"new_place": "you reached a new place", "place_named": "you reached {}", "text": 'the game said "{}"', "edge": "you walked off the {} edge", "left_place": "you left {}"}
SYSTEM = ("You keep a game player's memory and plan. You get the game, the plan, the failed steps, the last episodes, the action lines not yet summarised, the notes and what the game said. "
          'Reply with only one JSON object: {"episode": "at most 2 sentences: where, what was tried, what was learned", "goal": "the goal", '
          '"steps": [{"id": "g1", "text": "a step", "done": ONE of {"new_place": true} (the player is in an area not seen when the step began), {"place_named": "WORDS"} (the area or region name contains WORDS), '
          '{"text": "WORDS"} (a text read since the step began contains WORDS), {"edge": "north|south|east|west"} (the player walks off that side of the map), {"left_place": "a2"} (the player is no longer in area a2), '
          '"status": "todo|doing|done|failed|blocked", "parent": "id or empty", "why": "reason, for a failed or blocked step"}], '
          '"notes": [{"text": "one fact under 100 characters", "from": [numbers of the notes it comes from]}]}. '
          "Plan backwards from the goal: ask what must be true just before each step, until a step can be done from the current state; mark that one doing and keep the order of work. "
          "Make every done one of the five forms above. On a failed step, add a prerequisite step, swap in another way, or mark its parent blocked with the reason. "
          "Merge duplicate notes, drop wrong ones and keep at most 12. Leave out notes when they stay as they are. "
          'You get the screen as a picture with each cell labelled x,y and a measured Where line: trust them over what you remember of the game. To leave the place you are in, use {"left_place": "<its id>"}; new_place means a place never visited before. Never write a step whose done-test already holds.')
SCHEMA = {"type": "object", "required": ["episode", "steps"], "properties": {
    "episode": {"type": "string"}, "goal": {"type": "string"},
    "steps": {"type": "array", "items": {"type": "object", "required": ["id", "text", "done", "status"], "properties": {
        "id": {"type": "string"}, "text": {"type": "string"},
        "done": {"type": "object", "properties": {"new_place": {"type": "boolean"}, "place_named": {"type": "string"}, "text": {"type": "string"},
                                                  "edge": {"enum": list(EDGES)}, "left_place": {"type": "string"}}},
        "status": {"enum": list(STATUSES)}, "parent": {"type": "string"}, "why": {"type": "string"}}}},
    "notes": {"type": "array", "maxItems": MAX_NOTES, "items": {"type": "object", "required": ["text"], "properties": {
        "text": {"type": "string"}, "from": {"type": "array", "items": {"type": "integer"}}}}}}}


def _norm(text): return " ".join(str(text).split()).lower()
def _items(xs): return [x for x in xs if isinstance(x, dict)] if isinstance(xs, list) else []
def _step(plan, sid): return next((st for st in plan["steps"] if st["id"] == sid), None)
def _here(s): return s.map.region() if s.map.area else None
def _names(s):
    """The names the player is under now: the region's and the area's, joined."""
    if not s.map.area: return ""
    return " ".join(str(x) for x in (s.map.region(), s.map.areas[s.map.area].name) if x)


def load_plan(mem):
    path = Path(mem) / PLAN
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"goal": "", "steps": [], "failed": {}}


def save_plan(mem, plan):
    Path(mem).mkdir(parents=True, exist_ok=True)
    (Path(mem) / PLAN).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")


def episodes(mem):
    path = Path(mem) / EPISODES
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def typed_done(raw):
    """The step's done test when it is one of the five typed forms (exactly one key, a valid value), else None."""
    if not isinstance(raw, dict) or len(raw) != 1: return None
    (kind, val), = raw.items()
    if kind == "new_place" and val is True: return {kind: True}
    if kind in ("place_named", "text", "left_place") and isinstance(val, str) and val.strip(): return {kind: val.strip()}
    if kind == "edge" and val in EDGES: return {kind: val}
    return None


def done_text(st):
    """A step's done test as the plan shows it: its typed form, else the old done_when string."""
    done = st.get("done")
    if not done: return st.get("done_when", "")
    (kind, val), = done.items()
    return {"new_place": "a new place", "place_named": f'place named "{val}"', "text": f'text "{val}" read', "edge": f"walked off the {val} edge", "left_place": f"left {val}"}.get(kind, "")


def plan_lines(plan):
    """The plan as the state shows it: the goal, then up to 10 steps; the doing step with its done-test, failed and blocked steps with their why."""
    out = [f"Plan: {plan['goal']}"]
    for st in plan["steps"][:10]:
        line = f"  {MARKS.get(st['status'], '- ')}{st['id']} {st['text'][:100]}"
        if st["status"] == "doing": line += f" (done when: {done_text(st)})"
        if st["status"] in ("failed", "blocked") and st.get("why"): line += f" ({st['why']})"
        out.append(line)
    return out


def holds(done_when, texts, place):
    """The done-test holds: its quoted words (else the whole test) are in a text read, or it names the place the player is in."""
    quoted = re.search(r'"([^"]+)"', done_when)
    words = notes.words(place or "")
    arrival = re.search(r"\b(arriv|enter|reach)", done_when.lower())  # only an arrival test closes by place: "talk to OAK in Pallet Town" does not
    return _found(quoted.group(1) if quoted else done_when, texts) >= 0 or bool(arrival and words) and words <= notes.words(done_when)


def met(st, s, known):
    """The step's done test holds now. A typed `done` (new_place counts areas not in `known` when the step had no snapshot); else the old done_when string."""
    done = st.get("done")
    if not done: return holds(st.get("done_when", ""), s.texts[st.get("since", 0):], _here(s))
    (kind, val), = done.items()
    if kind == "new_place": return bool(s.map.area) and s.map.area not in set(st.get("areas", known))
    if kind == "place_named": return _norm(val) in _norm(_names(s))
    if kind == "text": return _found(val, s.texts[st.get("since", 0):]) >= 0
    if kind == "edge":  # an exit cut off that side since the step opened ("nothing untried left that way" closed steps that never had anything there; add back with an open-time snapshot if needed)
        return any(e.dir == EDGES[val] and e.step >= st.get("opened", 0) for e in s.map.exits())
    return bool(s.map.area) and s.map.area != val  # left_place


def _event(st):
    """What happened when a typed done-test held, for the news line."""
    if not st.get("done"): return "its test held"
    (kind, val), = st["done"].items()
    return EVENT[kind].format(val)


def _fail(plan, st, why):
    st.update(status="failed", why=why, tries=st.get("tries", 0) + 1)
    plan["failed"].setdefault(_norm(st["text"]), []).append(why)


class Reflector:
    """One per run. `before` runs at the start of a decision: the done-tests in code, then reflect when a trigger is on. `after` checks the done-tests and stalls, then applies the decision's `for` and `check`."""
    def __init__(self):
        self.areas, self.leads, self.told = set(), 0, set()
        self.doing, self.stall, self.idle, self.due = None, 0, 0, []  # due: reasons the last decision's check left for the next reflect
        self.sig, self.moved = None, 0  # the map and text counts last seen, and the decision they last changed
        self.circled = None  # the (a, b) pair of the circle reflect was last asked about (None once the player is out of it)

    def before(self, model, s, rv, game=""):
        plan = load_plan(s.map.folder)
        why, self.due = self.due, []
        closed = self._close(plan, s)
        if closed: save_plan(s.map.folder, plan)
        why += [f"step {st['id']} done" for st in closed]
        if s.step == 1: why.append("run start")
        if s.map.area and s.map.area not in self.areas: self.areas.add(s.map.area); why.append("a new area")
        told = set(getattr(s, "told", []))  # the reviewer sets it at the end of each decision: none yet on the first
        if len(rv.leads) > self.leads or told - self.told: why.append("the game said something new")
        self.leads, self.told = len(rv.leads), self.told | told
        doing = next((st["id"] for st in plan["steps"] if st["status"] == "doing"), None)
        self.stall, self.doing = (self.stall + 1 if doing == self.doing else 0), doing
        if self.stall >= STALL and s.journal.dry() >= STALL: why.append("the doing step is stuck")
        if len(s.journal.entries) - s.rolled > ROLL: why.append("action lines to summarise")
        circle = s.map.circling()  # going round between two places with nothing new: reflect names it (it never refuses an action)
        if circle is None: self.circled = None
        elif circle[:2] != self.circled:
            self.circled = circle[:2]
            a, b, n = circle
            why.append(f"going in circles between {s.map.describe(a)} and {s.map.describe(b)}, {n} visits{'' if s.journal.dry() == 0 else ', nothing new'}: fail the current step or add a new one")
        if self.idle >= NOGAIN: why.append("decisions with no step and nothing new")
        if why:
            reflect(model, s, "; ".join(why), game)
            self.stall = self.idle = 0

    def after(self, s, d):
        """The decision's reply. Its `for` (or nothing new) counts toward NOGAIN. Every open step's done-test is checked, and a doing step with nothing new fails. `check`: a done tick must be proven (the game's words since the step's `since`, or the place's name); a failure is recorded with its why."""
        self.idle = self.idle + 1 if not (d and d.serves) and s.journal.dry() else 0
        plan = load_plan(s.map.folder)
        closed = self._close(plan, s)
        self.due += [f"step {st['id']} done" for st in closed]
        stalled = self._stall(plan, s)  # always: it counts the decisions with nothing new
        changed = bool(closed) or stalled
        if d and d.check: changed = self._check(plan, s, d.check) or changed
        if changed: save_plan(s.map.folder, plan)

    def _close(self, plan, s):
        """The done-tests checked in code: a step whose test holds is done now, and its news line says what happened. Returns the steps closed."""
        closed = [st for st in plan["steps"] if st["status"] in ("todo", "doing") and met(st, s, self.areas)]
        for st in closed:
            st["status"] = "done"
            s.plan_news.append(f"Done: {st['id']} ({_event(st)})")
        return closed

    def _stall(self, plan, s):
        """A doing step open for STALL decisions with nothing new fails with the measured reason, and reflect is asked to amend the plan. Returns True when the plan changed."""
        sig = (sum(len(a.cells) for a in s.map.areas.values()), len(s.map.areas), len(s.texts))
        if sig != self.sig: self.sig, self.moved = sig, s.step
        st = next((st for st in plan["steps"] if st["status"] == "doing"), None)
        if not st: return False
        fresh = "opened" not in st  # a step written without its decision (an old plan): it opens now
        opened = st.setdefault("opened", s.step)
        if s.step - max(opened, self.moved) < STALL: return fresh
        circling = getattr(s.map, "circling", None)
        circ = circling() if callable(circling) else None
        last = s.journal.entries[-STALL:]
        if circ: reason = f"circling between {circ[0]} and {circ[1]}"
        elif len(last) == STALL and all(e.get("wake") == "skipped" for e in last): reason = "all actions skipped"
        else: reason = "no new cells"
        _fail(plan, st, reason)
        self.due.append(f"step {st['id']} stalled: {reason}; amend the plan")
        return True

    def _check(self, plan, s, check):
        """The model's own tick or failure. Returns True when the plan changed."""
        place, changed = _here(s), False
        for item in _items(check.get("done")):
            st = _step(plan, item.get("id"))
            if not st or st["status"] not in ("todo", "doing"): continue
            quote = item.get("quote") if isinstance(item.get("quote"), str) else ""
            if _found(quote, s.texts[st.get("since", 0):]) >= 0 or place and _norm(quote) == _norm(place):
                st["status"], changed = "done", True; self.due.append(f"step {st['id']} done")
            else: s.plan_news.append(f"Your check of {st['id']} was ignored: quote the game's words or name the place you arrived in.")
        for item in _items(check.get("failed")):
            st = _step(plan, item.get("id"))
            if st and st["status"] in ("todo", "doing"):
                _fail(plan, st, str(item.get("why") or "")); changed = True; self.due.append(f"step {st['id']} failed")
        return changed


def reflect(model, s, why, game=""):
    """One model call (role reflect, with the picture when there is one): the episode, the plan and the notes. A reply without an episode and steps changes nothing (no retry: this is the slow loop)."""
    mem, place = s.map.folder, s.map.region() if s.map.area else None
    plan, rows, eps = load_plan(mem), notes.load(mem), episodes(mem)
    unsummarised = s.journal.lines(len(s.journal.entries) - s.rolled) if len(s.journal.entries) > s.rolled else []
    said = [*(f'"{t[:200]}"' for t in s.texts[-3:]), *(f'"{x}"' for x in [*(l["quote"] for l in s.objectives), *getattr(s, "told", [])])]
    seen = ", ".join(f"{a} ({s.map.describe(a)})" for a in dict.fromkeys(a for _, a in s.map.visits))  # each place once, in first-visit order
    user = "\n".join([f"Game: {game_brief(game) or 'unknown'}", f"Why now: {why}",
                      *([f"Where: {s.map.describe(s.map.area, s.map.pos)}"] if s.map.area else []), *([f"Places visited: {seen}"] if seen else []),
                      f"Goal from the game: {s.goal}",
                      *(plan_lines(plan) if plan["steps"] else ["Plan: none yet."]),
                      "Failed steps:", *([f'  "{k}": {"; ".join(w)}' for k, w in plan["failed"].items()] or ["  none"]),
                      "Last episodes:", *([f"- {e['text']}" for e in eps[-4:]] or ["- none"]),
                      "Action lines not yet summarised:", *(unsummarised or ["none"]),
                      "Notes:", *([f"{i}. {r['text']}" for i, r in enumerate(rows, 1)] or ["none"]),
                      "The game said (last texts, open leads):", *([f"- {x}" for x in said] or ["- nothing"])])
    pic = getattr(s, "picture", None)
    data = _ask(model, "reflect", SYSTEM, user, [pic] if pic is not None else [], SCHEMA)
    if not data or not isinstance(data.get("episode"), str) or not isinstance(data.get("steps"), list): return
    if isinstance(data.get("goal"), str) and data["goal"].strip(): plan["goal"] = data["goal"].strip()[:150]
    old, steps = {st["id"]: st for st in plan["steps"]}, []
    for raw in _items(data["steps"]):
        sid, text = raw.get("id"), raw.get("text")
        if not isinstance(sid, str) or not isinstance(text, str) or not text.strip(): continue
        key, why_step = _norm(text), str(raw.get("why") or "").strip()
        if len(plan["failed"].get(key, [])) >= 2 and (not why_step or why_step in plan["failed"][key]):
            s.plan_news.append(f'Step "{text.strip()}" was dropped: it failed twice; give a new reason or another way.')
            continue
        prev = old.get(sid) if sid in old and _norm(old[sid]["text"]) == key else None
        since = prev["since"] if prev else len(s.texts)
        status = raw.get("status") if raw.get("status") in STATUSES else "todo"
        snap = prev if prev and "areas" in prev else None  # a step matching one before keeps its snapshot, whatever its status
        st = {"id": sid, "text": text.strip(), "done": typed_done(raw.get("done")), "status": status, "parent": str(raw.get("parent") or "") or None,
              "tries": prev.get("tries", 0) if prev else 0, "since": since,
              "areas": snap["areas"] if snap else sorted(s.map.areas),  # the areas known when the step began
              "opened": snap["opened"] if snap else s.step}  # the decision it became doing
        if why_step: st["why"] = why_step
        if not prev and st["done"] and met(st, s, set(s.map.areas)):  # a new step whose test already holds is not added
            s.plan_news.append(f'Step "{st["text"]}" was not added: its test already holds.'); continue
        if status == "done" and not met(st, s, set()): st["status"] = status = "todo"  # a tick needs the evidence, here too
        if status == "failed" and not (prev and prev["status"] == "failed"): _fail(plan, st, why_step)  # a new failure: counted, its why kept
        steps.append(st)
    plan["steps"] = steps
    plan["goal"] = plan["goal"] or s.goal
    save_plan(mem, plan)
    if isinstance(data.get("notes"), list):
        out = []
        for raw in _items(data["notes"])[:MAX_NOTES]:
            if not isinstance(raw.get("text"), str) or not raw["text"].strip(): continue
            ids = raw.get("from") if isinstance(raw.get("from"), list) else []
            src = [rows[i - 1] for i in ids if isinstance(i, int) and not isinstance(i, bool) and 0 < i <= len(rows)]
            out.append({**(src[0] if src else notes.row(s, "", s.step)), "text": raw["text"].strip()[:100]})
        notes.save(mem, out)
    last = len(s.journal.entries)
    if text := data["episode"].strip():
        Path(mem).mkdir(parents=True, exist_ok=True)
        with (Path(mem) / EPISODES).open("a", encoding="utf-8") as f:
            f.write(json.dumps({"text": text[:300], "place": s.map.area, "step": s.step, "from": s.rolled + 1, "to": last}, ensure_ascii=False) + "\n")
    s.rolled = last
