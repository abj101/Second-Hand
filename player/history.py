"""What the agent can count about its own recent past, in its own terms: the states it was in (fingerprints) and what came of each decision. Measured, for any game; the
state shows it, nothing is gated on it."""
from collections import Counter

WINDOW = 12  # decisions looked back for a state seen before
TALLY = 10  # decisions the progress line counts


def fingerprint(s, kind):
    """(key, words) of the state a decision starts from: on a place the area, the cell and the facing; on a menu the layout and the row under the cursor; else the screen kind and the
    last text. `words` says it for the state line."""
    if kind == "world" and s.map.area:
        return (kind, s.map.area, tuple(s.map.pos), s.map.facing), f"{s.map.area} {s.map.at() or tuple(s.map.pos)} facing {s.map.facing}"
    last = " ".join((s.texts[-1] if s.texts else "").split())[:40]
    return (kind, s.view.layout if s.view else "", last), f"{kind} after '{last}'" if last else kind


class History:
    def __init__(self): self.rows = []  # {"step", "key", "words", "did": [action texts], "new": bool}

    def see(self, step, key, words): self.rows.append({"step": step, "key": key, "words": words, "did": [], "new": False})

    def done(self, did):
        if self.rows: self.rows[-1]["did"] = list(did)

    def credit(self, entries):
        """Whether each decision gave anything new, from the journal (its last action is credited at the next observation)."""
        new = {e["step"] for e in entries if e.get("new")}
        for r in self.rows: r["new"] = r["step"] in new

    def lines(self, entries=()):
        """'Seen before: you were in this same state (a5 (5,4) facing RIGHT) at decisions 10, 12, 14, and nothing new came of it. What you did from here: use RIGHT x3.'
        and, when the last decisions cycle through the same few states, how many and how often."""
        if len(self.rows) < 2: return []
        self.credit(entries); cur = self.rows[-1]
        same = [r for r in self.rows[-WINDOW - 1:-1] if r["key"] == cur["key"]]
        if not same: return []
        did = Counter(a for r in same for a in r["did"])
        out = [f"Seen before: you were in this same state ({cur['words']}) at decision{'s' * (len(same) > 1)} {', '.join(str(r['step']) for r in same)}"
               + ("" if any(r["new"] for r in same) else ", and nothing new came of it") + "."
               + (" What you did from here: " + ", ".join(f"{a} x{n}" if n > 1 else a for a, n in did.most_common(4)) + "." if did else "")]
        if (p := self.cycle()): out.append(f"You are going round a loop of {p} states: the last {2 * p} decisions passed through the same {p} states twice with nothing new.")
        return out

    def cycle(self):
        """The period p (2..4) when the last 2p + 1 states repeat with period p and none of those decisions gave anything new, else 0."""
        keys = [r["key"] for r in self.rows]
        for p in (2, 3, 4):
            tail = self.rows[-2 * p - 1:]
            if len(tail) == 2 * p + 1 and all(keys[-1 - i] == keys[-1 - i - p] for i in range(p + 1)) and len({r["key"] for r in tail}) == p and not any(r["new"] for r in tail[:-1]): return p
        return 0


def progress(entries, step):
    """'Progress in the last 10 decisions: 0 new places, 1 new text, 2 other changes, 23 cells explored. Last new thing: decision 25 (text 'OAK: Hey!...').' from the journal."""
    es = [e for e in entries if step - TALLY <= e.get("step", 0) < step and "wake" in e]  # the state is built before decision `step` runs: the 10 before it
    new = [x for e in es for x in e.get("new", [])]
    places, texts = sum(x.startswith("area") for x in new), sum(x.startswith("text") for x in new)
    cells, last = sum(e.get("cells", 0) for e in es), next((e for e in reversed(entries) if e.get("new")), None)
    word = lambda n, w: f"{n} new {w}{'s' * (n != 1)}"
    return (f"Progress in the last {TALLY} decisions: {word(places, 'place')}, {word(texts, 'text')}, {len(new) - places - texts} other changes, {cells} cells explored."
            + (f" Last new thing: decision {last['step']} ({last['new'][0]})." if last else " Nothing new yet."))
