"""Looks (what each tile appearance did when walked) and a reader for the viewer's JSONL stores."""
from collections import Counter
import json
from pathlib import Path


ACTOR_KINDS = {"person", "npc", "character", "enemy", "monster", "animal"}
OUTCOME_CAP = 20  # enough presses to settle a majority per look+direction; raise if a look needs finer rates.


class Looks:
    def __init__(self, path: Path, run: str):
        self.path, self.run, self.rows, self.counts = Path(path), run, {}, {}
        self.outcome_counts, self.carry_looks = {}, set()
        self.group = {}  # look -> the shared list of looks linked with it (an animated tile shows several)
        self._sums = {}  # (first member, direction) -> pooled outcomes; routing asks per neighbour cell, so a big group must not be re-summed each time
        if self.path.exists():
            with self.path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and isinstance(row.get("id"), str): self._take(row)
                    except (json.JSONDecodeError, UnicodeError): continue
    def _take(self, row):
        self._sums.clear()
        if row.get("label") == "same": self.rows[row["id"]] = row; self._join(row["look"], row["other"]); return
        ident, (head, sep, outcome) = row["id"], row.get("label", "").partition(":")
        direction = head in ("UP", "DOWN", "LEFT", "RIGHT")
        if ident in self.rows and not direction: return  # floor/wall rows: first wins
        old = self.rows.get(ident); self.rows[ident] = row  # direction rows: last wins, so the index moves by the n difference
        if direction and sep: self.outcome_counts.setdefault((row["look"], head), Counter())[outcome] += row.get("n", 1) - (old.get("n", 1) if old else 0)
        if outcome.startswith("carried:"): self.carry_looks.update(self.members(row["look"]))
        self._count(row)
    def members(self, look): return self.group.get(look, [look])
    def _join(self, a, b):
        ga, gb = self.members(a), self.members(b)
        if ga is gb: return
        merged = ga + gb
        for look in merged: self.group[look] = merged
        if self.carry_looks.intersection(merged): self.carry_looks.update(merged)
    def link(self, a, b, place, cell, step):  # a and b alternated on one still cell: one tile, its outcomes pool
        if a == b or self.members(a) is self.members(b): return None
        row = {"id": "|".join(sorted((a, b))) + "|same", "look": a, "other": b, "label": "same", "run": self.run, "place": place, "cell": list(cell), "step": step}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream: stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._take(row)
        return row
    def add(self, look, label, place, cell, step):
        if label.partition(":")[0] in ("UP", "DOWN", "LEFT", "RIGHT"):
            ident = f"{look}|{self.run}|{label}"; prev = self.rows.get(ident)
            n = prev.get("n", 1) if prev else 0
            if n >= OUTCOME_CAP: return prev
            row = {"id": ident, "look": look, "label": label, "run": self.run, "place": place, "cell": list(cell), "step": step, "n": n + 1}
        else:
            ident = f"{look}|{self.run}|{place}@{cell[0]},{cell[1]}|{label}"
            if ident in self.rows: return self.rows[ident]
            row = {"id": ident, "look": look, "label": label, "run": self.run, "place": place, "cell": list(cell), "step": step}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream: stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._take(row)
        return row
    def _count(self, row):
        if row.get("label", "").partition(":")[0] in ("UP", "DOWN", "LEFT", "RIGHT"): return
        counts = self.counts.setdefault(row["look"], set()); counts.add(row["label"])
    def says(self, look):
        labels = self.counts.get(look, ())
        return next(iter(labels)) if len(labels) == 1 else "mixed" if labels else None

    def outcomes(self, look, direction):  # read-only to callers: the pooled Counter is shared until the next row arrives
        members = self.members(look); key = (members[0], direction)
        if key not in self._sums: self._sums[key] = sum((Counter(self.outcome_counts.get((member, direction), {})) for member in members), Counter())
        return self._sums[key]


def normalize_kind(kind: str) -> str:
    value = "_".join(str(kind or "").casefold().split(":", 1)[0].split())  # "dialogue box" == "dialogue_box"
    value = value[:-1] if value.endswith("s") else value
    return {"doorway": "door", "ui": "ui_element"}.get(value, value)


def _is_exit(kind, name) -> bool:  # category is part of identity: a passage is never the same thing as a wall or a sign on its tile
    return normalize_kind(kind) == "exit" or str(name or "").casefold().startswith("exit:")


def _actor(row: dict) -> bool:
    return row.get("anchor") == "actor" or normalize_kind(row.get("kind")) in ACTOR_KINDS


class Memory:
    """Read-only view of a run's memory/*.jsonl stores (the viewer's places and tiles)."""
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._data: dict[str, dict[str, dict]] = {}
        for path in self.root.glob("*.jsonl"):
            store = path.stem
            rows = self._data.setdefault(store, {})
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and isinstance(row.get("id"), str):
                            rows[row["id"]] = row
                    except (json.JSONDecodeError, UnicodeError):
                        continue

    def get(self, store: str, id: str) -> dict | None:
        return self._data.get(store, {}).get(id)

    def rows(self, store: str) -> list[dict]:
        return list(self._data.get(store, {}).values())
