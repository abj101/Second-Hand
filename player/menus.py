"""What each press did on a menu, learned passively: per menu (its key, from card.menu_key), what an A on each row and a B led to, and which menu each way opens. Code carries out
"pick X" along those ways when X is on another menu, so the state never lists them (listing them pulled the model off FIGHT into ITEM and RUN mid-battle). Logged (menus.jsonl);
shared between runs in a JSON file, loaded at start, and saved by adding only what each run noted."""
import json
import os
import re
from collections import Counter, deque
from pathlib import Path

HOPS = 3  # menus away from the one on screen that a way may go through


def norm(text):
    """Upper-case letters only: digits, '?', punctuation and spaces dropped, so 'SCRATCH 35/35' and 'SCRATCH 34/35' compare equal."""
    return re.sub(r"[^A-Z]", "", str(text).upper())


def _target(outcome):
    """The menu an outcome led to ('opened K2' or 'back to K2' gives K2), else None."""
    return next((outcome[len(w):] for w in ("opened ", "back to ") if outcome.startswith(w)), None)


def _read(path):
    """The shared file as {"rows", "rec"}; empty when there is no file or it is broken."""
    empty = {"rows": {}, "rec": []}
    if path is None or not path.exists(): return empty
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {"rows": {k: list(v) for k, v in data["rows"].items()}, "rec": [r for r in data["rec"] if isinstance(r, list) and len(r) == 4]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError): return empty


class Menus:
    def __init__(self, log=None, shared=None):
        self.log = Path(log) if log else None
        self.shared = Path(shared) if shared else None
        self.press = {}  # (screen kind, key) -> Counter of effects
        self.parent = {}  # menu key -> the menu an A opened it from (this run only, never saved)
        self.noted, self.seen = Counter(), {}  # what this run added to rec and the rows it saw: saved, then cleared
        data = _read(self.shared)
        self.rows = dict(data["rows"])  # menu key -> its row texts, as last seen on screen
        self.rec = {}  # (menu key, norm row or "B") -> Counter of outcomes
        for key, row, outcome, n in data["rec"]: self.rec.setdefault((key, row), Counter())[outcome] += n
        self.last = {k: c.most_common(1)[0][0] for k, c in self.rec.items()}  # (menu key, norm row or "B") -> the latest outcome (after loading: the most counted one)

    def note(self, kind_before, key_before, row_before, key, kind_after, key_after, effect, step, rows_after=None):
        """One press, classified by the caller: tallied per screen kind and key; an A on a menu row, or a B on a menu, records its outcome under that row ('B' for B).
        An A that opened a menu makes this menu its parent, unless that menu already has one or is one this menu came from (a loop back). rows_after: the row texts of the
        menu now on screen (None on a grid or no menu)."""
        self.press.setdefault((kind_before, key), Counter())[effect] += 1
        if rows_after is not None and key_after: self.rows[key_after] = self.seen[key_after] = list(rows_after)
        rk = "B" if key == "B" else norm(row_before or "")
        outcome = None
        if kind_before == "menu" and key_before and key in ("A", "B") and rk:
            outcome = f"opened {key_after}" if effect == "opened" and key_after else f"back to {key_after}" if key == "B" and key_after and effect == "changed screen" else effect
            self.rec.setdefault((key_before, rk), Counter())[outcome] += 1
            self.noted[(key_before, rk, outcome)] += 1
            self.last[(key_before, rk)] = outcome
            if effect == "opened" and key_after and key_after not in self.parent and key_after not in self._ancestry(key_before): self.parent[key_after] = key_before
        if self.log:
            with self.log.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"step": step, "kind": kind_before, "menu": key_before, "row": row_before, "key": key, "effect": effect, "outcome": outcome, "to": [kind_after, key_after]}) + "\n")

    def _ancestry(self, key):
        """The menu `key`, then the menu it was opened from, and so on (no loops)."""
        chain = [key]
        while chain[-1] in self.parent and self.parent[chain[-1]] not in chain: chain.append(self.parent[chain[-1]])
        return chain

    def steps(self, key):
        """The known moves from a menu: a B (to its parent, else to the menu the last B went back to), then each row whose A outcomes all opened a menu, to that menu.
        A row that ever did something else (a move that fights) is never pressed on the way."""
        out = []
        back = self.parent.get(key) or _target(self.last.get((key, "B"), ""))
        if back and back != key: out.append(("B", back))
        for (k, row), outs in self.rec.items():
            if k != key or row == "B" or not all(o.startswith("opened ") for o in outs): continue
            if to := _target(self.last.get((k, row), "")): out.append((row, to))
        return out

    def path(self, key, name):
        """The shortest way (breadth first, at most HOPS menus) from the menu `key` to a menu whose rows hold `name` (norm equality, never empty): [(row or "B", the menu
        it leads to), ...], or None. Never []: the caller looks at the screen first."""
        want = norm(name)
        if not want: return None
        seen, todo = {key}, deque([(key, [])])
        while todo:
            at, way = todo.popleft()
            if len(way) == HOPS: continue
            for step, to in self.steps(at):
                if to in seen: continue
                seen.add(to); way2 = [*way, (step, to)]
                if any(norm(r) == want for r in self.rows.get(to, [])): return way2
                todo.append((to, way2))
        return None

    def reach(self, key):
        """The row texts of every menu within HOPS steps, without the menu `key`'s own rows and without empty norms, no duplicates: what 'pick' can name off screen."""
        own = {norm(r) for r in self.rows.get(key, [])}
        seen, todo, found = {key}, deque([(key, 0)]), {}
        while todo:
            at, depth = todo.popleft()
            if depth == HOPS: continue
            for _, to in self.steps(at):
                if to in seen: continue
                seen.add(to); todo.append((to, depth + 1))
                for r in self.rows.get(to, []):
                    if norm(r) and norm(r) not in own: found.setdefault(norm(r), r)
        return list(found.values())

    def save(self):
        """Adds what this run noted to the shared file, re-reading it first so runs side by side keep each other's counts; then clears what it noted. No shared file: nothing."""
        if not self.shared or not (self.noted or self.seen): return
        data = _read(self.shared)
        rec = Counter()
        for key, row, outcome, n in data["rec"]: rec[(key, row, outcome)] += n
        for k, n in self.noted.items(): rec[k] += n
        self.shared.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.shared.with_name(self.shared.name + ".tmp")
        tmp.write_text(json.dumps({"rows": {**data["rows"], **self.seen}, "rec": [[k, r, o, n] for (k, r, o), n in rec.items()]}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.shared)
        self.noted, self.seen = Counter(), {}
