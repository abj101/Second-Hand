"""Small append-only cross-run lesson store."""
import json
import re
from pathlib import Path

ID_RE = re.compile(r"p_place_\d+|place:|thing:|frontier|\bq\d+\b|\bt\d+\b|\(-?\d+,\s*-?\d+\)|0x[0-9a-fA-F]+|step \d+|truth", re.I)


class Lessons:
    def __init__(self, path):
        self.path = Path(path)
        self.rows = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and isinstance(row.get("id"), str): self.rows[row["id"]] = row
                except (json.JSONDecodeError, UnicodeError):
                    continue

    def active(self):
        return [r for r in self.rows.values() if r.get("status") == "active"]

    def render(self, cap=20, chars=1200):
        """Render active lessons, including prior hurt outcomes; drop those past the character limit."""
        rows = sorted(self.active(), key=lambda r: (-r.get("confirms", 0), r.get("id", "")))[:cap]
        # all active lessons in prompt; FTS5 keyword retrieval over current screen text when active lessons exceed 20; embeddings only after that.
        out = []
        size = 0
        for row in rows:
            line = f'{row["id"]}: {row.get("text", "")} (when {row.get("when", "")}; confirmed in {len(row.get("lineages", []))} runs)'
            added = len(line) + bool(out)
            if size + added > chars: break
            out.append(line)
            size += added
        return "\n".join(out)


def backup(path):
    path = Path(path)
    if path.exists():
        path.with_suffix(path.suffix + ".bak").write_bytes(path.read_bytes())
