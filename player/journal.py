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

    def open(self, step, option, note, expect):
        self.entries.append({"n": len(self.entries) + 1, "step": step, "option": option, "note": note, "expect": expect})
        self._write()
        return self.entries[-1]["n"]

    def close(self, entry, *, wake, effects, outcome):
        self.entries[entry - 1].update(wake=wake, effects=effects, outcome=outcome)
        self._write()

    def lines(self, k=6):
        out = []
        for e in self.entries[max(0, len(self.entries) - k):]:
            got = f"{', '.join(e['effects'])} ({e['wake']})." if "wake" in e else "nothing yet."
            out.append(f"#{e['n']} {e['option'][:90]}. Expected: {e['expect']}. Got: {got}")
        return out
