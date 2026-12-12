import json
from pathlib import Path


class Journal:
    """Numbered open/close entries kept as JSON lines. Rewrites the whole file on every change (entries are few)."""

    def __init__(self, path):
        self.path = Path(path)
        self.entries = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines() if line.strip()] if self.path.exists() else []

    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self.entries), encoding="utf-8")

    def open(self, step, option, note):
        self.entries.append({"n": len(self.entries) + 1, "step": step, "option": option, "note": note})
        self._write()
        return self.entries[-1]["n"]

    def close(self, entry, *, wake, effects, outcome, **more):
        """`more`: key (the option's stable key), new (what the decision added to memory), cont (a standing order's continuation)."""
        self.entries[entry - 1].update(wake=wake, effects=effects, outcome=outcome, **more)
        self._write()

    def credit(self, entry, new, cells=0, info=""):
        """What the observation after the decision added too (the screen it led to). `new`: story; `cells`: ground explored, which is not story; `info`: a note for the line that is not story (never resets `dry`)."""
        e = self.entries[entry - 1]; e["new"] = [*e.get("new", []), *new]; e["cells"] = e.get("cells", 0) + cells
        if info: e["info"] = info
        self._write()


    def repeats(self, last=40, least=3):
        """[(action, times, last outcome)] of the actions in the last `last` entries that ran `least` or more times and never gave anything new, most first: measured, for the planner."""
        runs = {}
        for e in self.entries[-last:]:
            if "wake" in e: runs.setdefault(e["option"], []).append(e)
        out = [(o, len(es), es[-1].get("outcome", "")) for o, es in runs.items() if len(es) >= least and not any(e.get("new") for e in es)]
        return sorted(out, key=lambda r: -r[1])

    def dry(self):
        """Decisions since the last one that added something new."""
        return next((i for i, e in enumerate(reversed(self.entries)) if e.get("new")), len(self.entries))

    def lines(self, k=6):
        out, times = [], {}
        for e in self.entries:
            if e.get("key") and not e.get("cont"): times[e["key"]] = times.get(e["key"], 0) + 1
            if "wake" not in e: got = "nothing yet."
            elif "new" not in e: got = f"{', '.join(e['effects'])} ({e['wake']})."  # an entry from before progress was measured
            else:
                n, c = times.get(e.get("key"), 1), e.get("cells", 0)
                ex = [f"explored {c} cells"] if c else []
                shown = [x for x in e["new"] if not (e.get("game") and x.startswith("text '"))]  # a text the game said is on the Game part, not twice
                if shown: got = "new " + "; ".join([*shown[:2], *ex]) + "."
                elif e["new"]: got = "new text" + (f"; {ex[0]}" if ex else "") + "."
                elif e.get("info"): got = e["info"] + "."  # a small screen change (a typed letter) or a text read again: said on the line, not counted as new
                else:
                    parts = [*ex, *([f"{n}{'th' if 10 < n % 100 < 14 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')} time"] if n > 1 else [])]
                    got = "nothing new" + (f" ({', '.join(parts)})" if parts else "") + "."
            at = e.get("at")  # where the action left the player, measured (act._where)
            tail = f" {at[0].upper()}{at[1:]}." if at else ""
            if e.get("wake") == "stopped_short": tail = f" {e.get('outcome', '').split(';')[0].capitalize()}." + tail
            game = f" Game: {e['game']}." if e.get("game") else ""  # the game's own reactions, new or not
            out.append(f"#{e['n']} {e['option'][:90]}. Got: {got}{game}" + tail)
        return out[-k:]
