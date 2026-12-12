"""What each press did, learned passively: a menu's identity from its screen text, what each A and B on a menu led to, and per screen kind what each key did. Measured, for
any game, and logged (menus.jsonl); the state does not show it: a menu map in the state pulled the model off FIGHT into ITEM and RUN mid-battle (1 of 3 rival battles
ended, against 3 of 3; replayed without the map, FIGHT 12 of 12)."""
import json
import re
from collections import Counter
from pathlib import Path


def norm(text):
    """Upper-case letters only: digits, '?', punctuation and spaces dropped, so 'SCRATCH 35/35' and 'SCRATCH 34/35' compare equal."""
    return re.sub(r"[^A-Z]", "", str(text).upper())


class Menus:
    def __init__(self, log=None):
        self.log = Path(log) if log else None
        self.ids = {}  # norm key of a menu's screen text -> "m1", "m2", ...
        self.rec = {}  # (menu id, norm row or "B") -> Counter of outcomes
        self.press = {}  # (screen kind, key) -> Counter of effects

    def ident(self, rows):
        """The menu's id from its screen rows: the same text (whatever digits or noise) gives the same id, new text the next one; None when there is no text."""
        key = tuple(k for r in rows if (k := norm(r)))
        if not key: return None
        return self.ids.setdefault(key, f"m{len(self.ids) + 1}")

    def note(self, kind_before, mid_before, row_before, key, kind_after, mid_after, effect, step):
        """One press, classified by the caller: tallied per screen kind and key; an A on a menu row, or a B on a menu, also records its outcome under that row ('B' for B)."""
        self.press.setdefault((kind_before, key), Counter())[effect] += 1
        rk = "B" if key == "B" else norm(row_before or "")
        outcome = None
        if kind_before == "menu" and mid_before and key in ("A", "B") and rk:
            outcome = f"opened {mid_after}" if effect == "opened" and mid_after else f"back to {mid_after}" if key == "B" and mid_after and effect == "changed screen" else effect
            self.rec.setdefault((mid_before, rk), Counter())[outcome] += 1
        if self.log:
            with self.log.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"step": step, "kind": kind_before, "menu": mid_before, "row": row_before, "key": key, "effect": effect, "outcome": outcome, "to": [kind_after, mid_after]}) + "\n")
