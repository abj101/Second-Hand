"""Intents: reminders the player sets for itself ("when CONDITION, then INSTRUCTION"), kept per run, checked by code every decision and shown in place of the goal line when one falls due.
Conditions are measured by code that already exists: arriving at a place (the map's name for it), a named thing or person in sight (signs and said records), and low health (watch). The model only writes them; `add` refuses any name the game never showed.
Each reminder may name an `until` condition that code measures too: when it holds the reminder is done. Notes about places are kept apart and shown when the player is in that place."""
import json
import re
from pathlib import Path

from bench.executor import DELTA
from player import watch
from player.card import kind as screen_kind
from player.signs import _key

KINDS = ("arrive", "see", "meter_low")
ANSWERS = ("done", "doing it now", "not yet")  # the model's answer to a due reminder
OPEN, DUE_SHOWN, PENDING_SHOWN, NOTES = 5, 2, 3, 12  # open intents at once; due lines shown; pending lines shown; place notes kept
CAPS = r"(?<![^\W\d_])[A-Z][A-ZÀ-ɏ.'’]*[A-Z](?:[ .][A-Z][A-ZÀ-ɏ.'’]*[A-Z])*"  # a word group in capitals; accented small letters may sit inside (as in a brand name)
HEARD = 1  # decisions a line somebody spoke stays a sign that they are here
WINDOW = (5, 4)  # `see`: how far (cells, across and down) from the player a named thing counts as in sight
ANSWER_LINE = 'Answer "reminder": "carried out: the state shows it done" only when the state shows it, "working on it with these actions" when your actions now work on it, else "not carried out yet".'


def _same(a, b):
    ka, kb = _key(a), _key(b)
    return bool(ka and kb) and (ka == kb or ka in kb or kb in ka)


def _has(name, *texts):
    k = _key(name)
    return bool(k) and any(k in _key(t) for t in texts if t)


def _place(s):
    """The name of the place the player is in: the sign split, else the area's name or label; None when there is none."""
    m = s.map
    if m.area is None: return None
    named = m.region()
    if named: return named
    a = m.areas.get(m.area)
    return (a.name or a.label) if a else None


def _world(s): return screen_kind(s) == "world"


def _low(s):
    h = watch.health(s.readings, "you")
    return h is not None and h < watch.LOW


def _mark(s, cell):
    """The mark the last map showed `cell` under ('n1', 'B'), '' when it has none."""
    glyph = ((s.map.shown or {}).get("glyphs") or {}).get(cell, "").rstrip("?")
    return glyph if glyph[:1].isalpha() or glyph[:1] in "+!*" and len(glyph) > 1 else ""


def _cond(i):
    return {"arrive": f"when you arrive in {i['on']}", "see": f"when {i['on']} is in sight", "meter_low": "when your health is low"}[i["when"]]


class Intents:
    def __init__(self, mem_folder):
        self.folder, self.open, self.notes, self.ids, self._shown = Path(mem_folder), [], [], 0, []
        self.own = set()  # keys of the player's own names: its name and the names its side's readouts showed (a reminder to see itself is no reminder)

    # ---- names the game has shown ----
    def _places(self, s):
        m = s.map
        out = [n for sign in m.signs.values() for n in (sign["name"], *sign["ends"])] + list(m.unfound())
        out += [n for a in m.areas.values() for n in (a.name, a.label) if n]
        out += [lab for a in m.areas for _, lab, _ in m.labelled(a)]  # written names on the map (plates beside doors)
        return _uniq(out)

    def _people(self, s): return _uniq(r.get("speaker", "") for r in s.said)

    def _words(self, s, texts=()):
        """Names written in capitals in the game's texts (signs, said records and `texts`): word groups like "SEED SHOP" or "DR.MOSS", 4 letters or more."""
        texts = [sign["text"] for sign in s.map.signs.values()] + [r["text"] for r in s.said] + list(texts)
        return _uniq(n.strip() for n in re.findall(CAPS, " ".join(texts)) if len(_key(n)) >= 4)

    def names(self, s, texts=()):
        """The names an intent may use: places, people, and names in capitals from the game's texts (`texts`: lines just read, not yet in a record)."""
        return _uniq(self._places(s) + self._people(s) + self._words(s, texts))

    def here(self, s, on): return _same(on, _place(s) or "")

    # ---- conditions ----
    def _cells(self, s, on):
        """Cells in the current area where something carrying `on` is: its signs, the said records it spoke (faced cell, else where the player stood), its written name."""
        area = s.map.area
        out = [cell for (a, cell), sign in s.map.signs.items() if a == area and _has(on, sign["name"], sign["text"])]
        out += [tuple(r["faced_cell"] or r["pos"]) for r in s.said if r.get("area") == area and _same(on, r.get("speaker", "")) and s.step - r.get("at", r.get("step", 0)) <= HEARD]  # they spoke just now (OAK speaks as "OAK", the errand says "PROF.OAK"; where somebody once spoke is not where they are: vb11_1 closed the parcel errand at Oak's old spot in the town): somebody else saying the name is not seeing them (vb7_1, vb8_2 closed the parcel errand in the shop; the clerk behind the counter counts as a faced thing)
        out += [at for at, label, _ in s.map.labelled() if _same(on, label)]  # a written name on the map (a plate)
        return out

    def fires(self, i, s):
        if i["when"] == "meter_low": return _low(s)
        if not _world(s): return False
        if i["when"] == "arrive": return self.here(s, i["on"])
        last = next((r for r in reversed(getattr(s, "said", ())) if r.get("speaker") and _same(i["on"], r["speaker"])), None)
        came = max((d for d, a in getattr(s.map, "visits", ()) if a == s.map.area), default=-1)
        if last and last.get("area") == s.map.area and came > i["set"]: return True  # back in the room they last spoke in: one who speaks only when spoken to (vb12_1: Oak in his lab) is likely there
        px, py = s.map.pos
        return any(abs(c[0] - px) <= WINDOW[0] and abs(c[1] - py) <= WINDOW[1] for c in self._cells(s, i["on"]))

    def _holds(self, u, s):
        """An `until` condition: meter_ok is health back (a reading exists and is not low); arrive and see are as `fires`."""
        if u["when"] == "meter_ok": return not _low(s) and watch.health(s.readings, "you") is not None
        return self.fires(u, s)

    # ---- lifetime ----
    def add(self, when, on, then, line, source, step, s, until=None):
        """Adds an intent, or updates the open one with the same condition and name. Returns it, or None when refused (logged either way)."""
        on, then = (on or "").strip(), (then or "").strip()
        if until and until.get("when") == when and _key(until.get("on", "")) == _key(on): until = None  # the trigger itself is no sign it was carried out (it would close the moment it fell due): the model's "done" ends it
        base = {"when": when, "on": on, "then": then, "line": line, "source": source, "set": step, "until": until}
        places, words = {_key(n) for n in self._places(s) + self._people(s)}, {_key(w) for w in self._words(s, [line])}
        if when == "arrive" and _key(on) not in places and _key(on) in words: when = base["when"] = "see"  # arriving at a thing the game named (a shop): it counts once it is in sight
        known = places | (words if when == "see" else set())
        why = ("empty" if not on or not then else "unknown kind" if when not in KINDS else "no instruction" if len(re.findall(r"[^\W\d_]+", then)) < 2
               else "copied" if line and _key(then) in _key(line)
               else "own name" if when != "meter_low" and _key(on) in self.own | {_key(getattr(s, "name", "") or "")} - {""}
               else "unknown name" if _key(on) not in known else "already here" if when == "arrive" and self.here(s, on) else "")
        if why: self._log(step, "refuse", {**base, "why": why}); return None
        dup = next((i for i in self.open if i["when"] == when and _key(i["on"]) == _key(on)), None)
        if dup:
            dup.update(then=then, line=line, set=step, until=until); self._log(step, "add", dup); return dup
        if len(self.open) >= OPEN:
            pending = [i for i in self.open if i["due"] is None]
            if not pending: self._log(step, "refuse", {**base, "why": "cap"}); return None
            self._end(min(pending, key=lambda i: i["id"]), step, "drop", "cap")
        self.ids += 1
        i = {"id": self.ids, **base, "due": None, "shown": 0, "handled": 0, "done": None, "dropped": None, "why": ""}
        self.open.append(i); self._log(step, "add", i); return i

    def note(self, on, then, line, step, s):
        """A note about a place the game told the player of. The same place updates its note; past NOTES the oldest goes."""
        on, then = (on or "").strip(), (then or "").strip()
        if not on or not then: return None
        dup = next((n for n in self.notes if _key(n["on"]) == _key(on)), None)
        if dup: dup.update(then=then, line=line, set=step)
        else:
            if len(self.notes) >= NOTES: self.notes.pop(0)
            dup = {"on": on, "then": then, "line": line, "set": step}; self.notes.append(dup)
        self._log(step, "note", dup); return dup

    def _active(self, i, s): return not getattr(s, "battle", False) or i["when"] == "meter_low"  # in a fight only meter intents are shown, ticked or checked

    def _due(self, s):
        """The due intents shown this decision, newest first."""
        due = sorted((i for i in self.open if i["due"] is not None and self._active(i, s)), key=lambda i: -i["id"])
        return due[:DUE_SHOWN]

    def tick(self, s):
        """Once per decision, before the state is built: closes an intent whose `until` holds (a due one, or a pending one whose `until` is not its trigger; a pending meter_ok is no end before the meter ever dips), makes pending ones due when their condition holds, and counts the due ones shown."""
        self.own |= {_key(r.value) for r in getattr(s, "readings", ()) if r.owner == "you" and r.kind == "name" and isinstance(r.value, str) and _key(r.value)}
        for i in list(self.open):
            u = i["until"]
            if u and (i["due"] is not None or (u != {"when": i["when"], "on": i["on"]} and u["when"] != "meter_ok")) and self._holds(u, s):
                i["done"], i["why"] = s.step, "until"; self.open.remove(i); self._log(s.step, "done", i)
        for i in self.open:
            if i["due"] is None and self._active(i, s) and self.fires(i, s): i["due"] = s.step; self._log(s.step, "due", i)
        self._shown = [i["id"] for i in self._due(s)]
        for i in self.open:
            if i["id"] in self._shown: i["shown"] += 1; self._log(s.step, "shown", i)

    def showing_due(self, s): return bool(self._due(s))

    def handle(self, step, answer):
        """The model's answer to 'is what is due carried out?' about the first due line shown: "done" closes it; the others are logged on it and it stays open. Returns the intent, or None."""
        if answer not in ANSWERS or not self._shown: return None
        i = next((x for x in self.open if x["id"] == self._shown[0]), None)
        self._shown = []
        if i is None: return None
        if answer == "done": i["done"] = step; self.open.remove(i); self._log(step, "done", i)
        else: i["handled"] += 1; self._log(step, "handle", {**i, "answer": answer})
        return i

    def _end(self, i, step, event, why):
        i["dropped"], i["why"] = step, why; self.open.remove(i); self._log(step, event, i)

    # ---- display ----
    def _where(self, s, i):
        """'Where it is' line for a due intent whose name is in the current area, or None."""
        cells = self._cells(s, i["on"])
        last = self._spoke(s, i)
        if hasattr(s.map, "ascii") and s.map.area in s.map.areas: s.map.ascii(now=s.step)  # the marks of this decision's map (the card draws it after the reminder lines)
        if not cells and last and last.get("area") == s.map.area and last.get("faced_cell") and s.map.shown:  # vb24_r1: Oak answered A at his cell at decision 50, the line said "not known", and an aide was checked 4 times
            cell, (ox, oy) = tuple(last["faced_cell"]), s.map.shown["origin"]
            mark = f", mark {g}" if (g := _mark(s, cell)) else ""
            side = next((d for d, (dx, dy) in DELTA.items() if (s.map.pos[0] + dx, s.map.pos[1] + dy) == cell), None)  # vb25_r1: stood under Oak facing him at 99, then checked an aide
            here = f" You stand next to it now ({side} of you): check it." if side else ""
            return f'Where it is: {last["speaker"]} last spoke at decision {last.get("step", "?")} when you pressed A facing ({cell[0] - ox},{cell[1] - oy}){mark}; somebody who stands still is likely there still, and what they say can change once things change.{here}' + self._since(s, i)
        if not cells and last and last.get("area") == s.map.area:  # vb13_1: due in Oak's lab with no line on where he stands; where he spoke is no cell (vb14_1: the escort's arrival spot), the people in sight are the measured candidates
            return f'Where it is: {last["speaker"]} last spoke in this room at decision {last.get("step", "?")}; where they stand now is not known: somebody who stands still is drawn as a thing, not a person. Who to check: "Not found out yet here" below, and the ones who spoke here before (the ! lines): what somebody says can change once things change.' + self._since(s, i)  # vb15_1: a "people in sight" list was the starter balls (moving sprites); Oak stood still as an odd-looking cell; vb24_1: Oak had answered once, so was no longer to check
        if not cells or s.map.shown is None: return None
        px, py = s.map.pos
        cell = min(cells, key=lambda c: abs(c[0] - px) + abs(c[1] - py))
        ox, oy = s.map.shown["origin"]
        glyph = _mark(s, cell)
        mark = f", mark {glyph}" if glyph else ""
        route = s.map.route(cell)
        steps = f"; {len(route)} steps away" if route is not None else ""
        return f'Where it is: "{i["on"]}" was read at ({cell[0] - ox},{cell[1] - oy}){mark}{steps}.' + self._since(s, i)

    def _spoke(self, s, i):
        """The last said record whose speaker is the errand's somebody, or None."""
        return next((r for r in reversed(getattr(s, "said", ())) if r.get("speaker") and _same(i["on"], r["speaker"])), None)

    def _since(self, s, i):
        """' X has said nothing since it fell due.' for an errand about somebody who speaks and has not since: a measured fact the 'done' answer can be weighed against."""
        talks = [r for r in getattr(s, "said", ()) if r.get("speaker") and _same(i["on"], r["speaker"])]
        return f' {i["on"]} has said nothing since it fell due.' if talks and all(r.get("step", 0) < i["due"] for r in talks) else ""

    def _written(self, s, text):
        """Up to two lines for written names on the map here that `text` (a note) names: where each is, by its mark and steps."""
        out = []
        for cell, label, _ in s.map.labelled():
            if not _has(label, text): continue
            glyph, route = _mark(s, cell), s.map.route(cell)
            out.append(f"  {label} is written on the map{f' at {glyph}' if glyph else ''}{f', {len(route)} steps away' if route is not None else ''}.")
        return out[:2]

    def lines(self, s):
        """The display lines that replace the goal line: due ones (newest first, each with where it is, and the answer line under the first), else the pending ones (oldest first); then the notes about this place."""
        out, due = [], self._due(s)
        if due:
            for k, i in enumerate(due):
                out.append(f"Reminder you set at decision {i['set']} ({_cond(i)}), now due: {i['then']}")
                if (w := self._where(s, i)): out.append(w)
                if k == 0: out.append(ANSWER_LINE)
        else:
            for i in [i for i in self.open if i["due"] is None and self._active(i, s)][:PENDING_SHOWN]:
                out.append(f"For later (not due yet): {_cond(i)}, {i['then']}")
                if (w := self._met(s, i["on"])): out.append(w)
        if not getattr(s, "battle", False):
            for n in [n for n in self.notes if self.here(s, n["on"])][:2]:
                out.append(f"Note about {n['on']} (you were told at decision {n['set']}): {n['then']}")
                out += self._written(s, n["then"])
        return out

    def _last(self, s, on):
        """(speaker, area, outside, decision) of the place `on` last spoke, when it is not here: the room, and the part of the place its door leads from (the Places graph). None otherwise."""
        m, said = s.map, getattr(s, "said", ())
        rec = next((r for r in reversed(said) if r.get("speaker") and _same(on, r["speaker"])), None)
        if not rec or not rec.get("area") or rec["area"] == m.area: return None
        came = next((e for e in m.exits() if e.to_area == rec["area"] and e.area != rec["area"]), None)
        return rec["speaker"], rec["area"], (m.region(came.area, came.pos) or came.area) if came else None, rec["step"]

    def _met(self, s, on):
        """'  Last met: ...' under a pending errand about somebody: where they last spoke, so a 'when X is in sight' errand says where to go."""
        if not (w := self._last(s, on)): return None
        who, area, outside, step = w
        return f"  Last met: {who} spoke in {area}" + (f" (a room entered from {outside})" if outside else "") + f' at decision {step}; {{"do":"explore","place":"{area}"}} goes there.'

    def ways(self, s):
        """The 'Ways on from here' lines for the pending errands about somebody who spoke elsewhere: listed first, as the model picks from that list (E9: explore to where Oak last spoke 18 of 25
        decisions with it, 0 of 25 with the Last met line alone)."""
        out = []
        for i in self._due(s):  # E11: a due errand's 'check <mark>' way, where its somebody last answered A in this room: 42/42 replays went there, 10/42 with the Where line alone
            if (r := self._spoke(s, i)) and r.get("area") == s.map.area and r.get("faced_cell") and s.map.shown and not self._cells(s, i["on"]) and (g := _mark(s, tuple(r["faced_cell"]))):
                out.append(f"check {g}: where {r['speaker']} last answered when you pressed A; your errand: {i['then']}")
        for i in [i for i in self.open if i["due"] is None and self._active(i, s)][:PENDING_SHOWN]:
            if (w := self._last(s, i["on"])):
                who, area, outside, _ = w
                out.append(f"explore {area}: where {who} last spoke" + (f" (a room entered from {outside})" if outside else "") + f"; your errand: {i['then']}")
        return out

    def summary(self): return {"open": len(self.open), "due": sum(i["due"] is not None for i in self.open)}

    # ---- files ----
    def _log(self, step, event, i):
        self.folder.mkdir(parents=True, exist_ok=True)
        with (self.folder / "intents.log.jsonl").open("a", encoding="utf-8") as f: f.write(json.dumps({"step": step, "event": event, "intent": i}, ensure_ascii=False) + "\n")

    def save(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "intents.json").write_text(json.dumps({"open": self.open, "notes": self.notes}, ensure_ascii=False, indent=1), encoding="utf-8")


def _uniq(names):
    seen, out = set(), []
    for n in names:
        k = _key(n or "")
        if k and k not in seen: seen.add(k); out.append(n)
    return out
