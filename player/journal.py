import json
from collections import Counter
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

    def picks(self, cells=False):
        """{option key: [what each pick gave (a list of story, empty = nothing new)]}; an order's continuations count for the pick they carry on. `cells`: each pick is (story, cells explored)."""
        out, last, ground = {}, None, {}
        for e in self.entries:
            k = e.get("key")
            if not k: continue
            if e.get("cont") and last is not None and last[0] == k: last[1].extend(e.get("new") or []); ground[id(last[1])] += e.get("cells", 0)
            else: last = (k, list(e.get("new") or [])); out.setdefault(k, []).append(last[1]); ground[id(last[1])] = e.get("cells", 0)
        return {k: [(p, ground[id(p)]) for p in v] for k, v in out.items()} if cells else out

    def stuck(self):
        """Keys picked 3 or more times with nothing new in the last 3 picks; and F's floor, whatever was new: a menu row picked twice with the same menu back on screen (`idle`),
        a world option picked 3 times with the screen unchanged (`nochange`), dropped for the run."""
        idle, same = (Counter(e["key"] for e in self.entries if e.get("key") and e.get(f) and not e.get("cont")) for f in ("idle", "nochange"))
        return {k for k, p in self.picks().items() if len(p) >= 3 and not any(p[-3:])} | {k for k, c in idle.items() if c >= 2} | {k for k, c in same.items() if c >= 3}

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
                if e["new"]: got = "new " + "; ".join([*e["new"][:2], *ex]) + "."
                elif e.get("info"): got = e["info"] + "."  # a small screen change (a typed letter) or a text read again: said on the line, not counted as new
                else:
                    parts = [*ex, *([f"{n}{'th' if 10 < n % 100 < 14 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')} time"] if n > 1 else [])]
                    got = "nothing new" + (f" ({', '.join(parts)})" if parts else "") + "."
            at = e.get("at")  # where the action left the player, measured (act._where)
            tail = f" {at[0].upper()}{at[1:]}." if at else ""
            if e.get("wake") == "stopped_short": tail = f" {e.get('outcome', '').split(';')[0].capitalize()}." + tail
            out.append(f"#{e['n']} {e['option'][:90]}. Got: {got}" + tail)
        return out[-k:]
