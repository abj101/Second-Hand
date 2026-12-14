"""What each thing turned out to be, by its look (the picture of its cell): the kind the model gave it once from a close-up (a guess), and what pressing the interact button at it did
(measured; it outranks the guess). Shared between the runs of a game in a JSON file, so a thing learned once is known the next time that look is seen, anywhere.
In 39 logged runs no look ever did both (text and nothing): what one did, the next one like it did too."""
import hashlib
import json
import os
from pathlib import Path

KINDS = ("sign or notice", "person or creature", "item or container", "door or entrance", "building part", "plant or tree", "fence or rock", "ground or path", "water", "other")  # any game; the first three are worth a press
ASKS = 2  # places a look is named from: one picture stands for most signs of the game; it was named a sign or a door in 24 of 33 areas from one place and in 29 from two
DUD = 2  # presses that showed nothing, with never a text, before a look is left out


def _read(path):
    try: return {k: v for k, v in json.loads(path.read_text(encoding="utf-8")).items() if isinstance(v, dict)} if path and path.exists() else {}
    except (OSError, ValueError, AttributeError): return {}


def _add(row, new):
    """`new` put into `row`: counts add up, the kind and the last text are replaced."""
    for k, v in new.items(): row[k] = row.get(k, 0) + v if k in ("text", "none") else list(dict.fromkeys([*row.get(k, []), *v])) if k == "views" else v
    return row


class Things:
    def __init__(self, shared=None):
        self.shared = Path(shared) if shared else None
        self.rows, self.new, self.tried, self.heard = _read(self.shared), {}, set(), {}  # look -> {"kind", "views" (the pictures it was named from), "text", "none", "said"}; what this run added since the last save; the looks this run pressed at; look -> {place: its first words there}

    def _note(self, look, **new):
        for rows in (self.rows, self.new): _add(rows.setdefault(look, {}), new)

    def name(self, look, kind, view="", text=""):
        """The model's answer from one place. A sign, then a door, stays once it was said; else the first answer does. `text`: the words written on the look (a plate, a name over a shop); the first one stays."""
        row = self.rows.get(look, {}); old = row.get("kind"); first = lambda k: {KINDS[0]: 0, KINDS[3]: 1, "other": 3, None: 4}.get(k, 2)
        self._note(look, kind=kind if first(kind) < first(old) else old, views=[view], read=True, **({"label": text} if text and not row.get("label") else {}))

    def label(self, look):
        """The words written on the look (its name on the map), "" when none was read."""
        return self.rows.get(look, {}).get("label", "")

    def view(self, pic):
        """What tells one place a look was shown from apart from another: its close-up."""
        return hashlib.blake2b(pic.tobytes(), digest_size=6).hexdigest()

    def did(self, look, out, said="", at=None):
        """One interact press at `look`: out is 'text' or 'none'. `at`: where it stands. The same words in two places are noted `alike`, other words `varies` (signs share one picture)."""
        if out == "text" and said and at is not None:
            words, heard = "".join(c for c in said.lower() if c.isalnum()), self.heard.setdefault(look, {}); others = {w for p, w in heard.items() if p != at}; heard[at] = words
            if others: self._note(look, **{"alike" if others == {words} else "varies": True})
        self.tried.add(look); self._note(look, **{out: 1}, **({"said": " ".join(said.split())[:80]} if out == "text" and said else {}))

    def asks(self, look):
        """How many places the look was named from, or None when nothing is left to ask: a press answered, it is named a sign, or ASKS places were tried."""
        r = self.rows.get(look, {}); n = len(r.get("views", ()))
        if r.get("kind") and not r.get("read") and r.get("kind") not in ("ground or path", "water", "plant or tree"): return 0  # named before close-ups asked for written words: once more, for its text
        return None if r.get("text") or r.get("none") or r.get("kind") == KINDS[0] or n >= ASKS else n

    def rank(self, look):
        """How much a press at it promises, best first: 0 one like it showed a text, 1 it looks like a sign, a person or an item, 2 not known yet, 3 it looks like a door or one showed nothing; None: scenery, a dud, or a fixed thing that said the same in two places."""
        r = self.rows.get(look, {}); kind = r.get("kind")
        if r.get("alike") and not r.get("varies") and kind not in KINDS[1:3]: return None  # it says the same everywhere (a bookshelf): known
        if r.get("text"): return 0
        if r.get("none", 0) >= DUD: return None
        if r.get("none"): return 3
        return 1 if kind in KINDS[:3] else 3 if kind == KINDS[3] else 2 if kind in (None, "", "other") else None

    def readable(self, look):
        """What exploring presses at by itself: what was named a sign, or a door though nobody walks through it (signs are taken for doors), until a press showed nothing; and what showed a text and
        is no person or item (a computer opens a menu, an item is taken: the player's choice)."""
        r = self.rows.get(look, {}); kind = r.get("kind")
        return not r.get("none") and (kind in (KINDS[0], KINDS[3]) or bool(r.get("text")) and kind not in (*KINDS[1:3], None))

    def words(self, look):
        """'looks like: sign or notice' (the guess) or 'one like it showed a text 5 of 5 times, last "..."' (measured)."""
        r = self.rows.get(look, {}); n = r.get("text", 0)
        if n: return f"one like it showed a text {n} of {n + r.get('none', 0)} times" + (f', last "{r["said"]}"' if r.get("said") else "")
        kind, dud = r.get("kind"), "; one like it showed nothing" if r.get("none") else ""
        if dud: return (f"looks like: {kind}" if kind else "not known what it is") + dud
        return f"looks like: {kind}" if kind and kind != "other" else "not known what it is"

    def save(self):
        """Adds what this run noted to the shared file, read again first so runs side by side keep each other's counts."""
        if not self.shared or not self.new: return
        rows = _read(self.shared)
        for look, new in self.new.items(): _add(rows.setdefault(look, {}), new)
        self.shared.parent.mkdir(parents=True, exist_ok=True); tmp = self.shared.with_name(self.shared.name + ".tmp")
        tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=0), encoding="utf-8"); os.replace(tmp, self.shared)
        self.new = {}
