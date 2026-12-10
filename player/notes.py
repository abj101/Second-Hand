"""The notes the model writes under `--free` (`remember`): memory/notes.jsonl, shown on the state by place and by the people or things on screen,
and searched by word overlap for `recall`."""
import json
import re
from pathlib import Path

FILE, SHOWN, HITS = "notes.jsonl", 8, 5  # SHOWN: notes on the state; HITS: sources a recall keeps


def words(text): return set(re.findall(r"[a-z]{3,}", str(text).lower()))


def load(mem):
    path = Path(mem) / FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def row(s, text, step):
    """One note at the player's place now: the text, the area id, the place name when the map has one, the step and the cell."""
    out = {"text": text, "place": s.map.area, "step": step, "pos": list(s.map.pos)}
    if name := s.map.region(): out["where"] = name
    return out


def add(s, text, step):
    Path(s.map.folder).mkdir(parents=True, exist_ok=True)
    with (Path(s.map.folder) / FILE).open("a", encoding="utf-8") as f: f.write(json.dumps(row(s, text, step), ensure_ascii=False) + "\n")


def save(folder, rows):
    """Rewrites the whole file: reflect's curation (merged, dropped, corrected notes)."""
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / FILE).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def ranked(s, rows):
    """Every note in the order the state shows it, each once: this place's (newest first), then those sharing a word with a person or thing seen here, then the rest newest first."""
    here = {w for r in (s.records.recs.values() if s.records else ()) if r.spot and r.spot[0] == s.map.area for n in r.names for w in words(n)}
    newest = list(reversed(range(len(rows))))
    order = [*(i for i in newest if rows[i]["place"] == s.map.area), *(i for i in newest if words(rows[i]["text"]) & here), *newest]
    return [rows[i] for i in dict.fromkeys(order)]


def search(s, query, rows):
    """`recall`: the HITS sources sharing the most words with the query (notes, game texts, the texts of said-cells, record names), each line cut to 120 characters."""
    want = words(query)
    pool = [("note:", r["text"]) for r in rows] + [("text:", t) for t in s.texts] + [(f"said ({e.pos[0]},{e.pos[1]}):", e.said) for e in s.map.edges.values() if e.said]
    if s.records: pool += [("record:", name) for r in s.records.recs.values() for name in r.names]
    best = sorted(((len(want & words(text)), label, text) for label, text in pool if want & words(text)), key=lambda h: -h[0])[:HITS]
    return [f"{label} {text}"[:120] for _, label, text in best]
