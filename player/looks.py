"""What each look does: outcome counts per raw look and action (no grouping), kind labels, a near-match slot for partly covered tiles."""
import json
import sys
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image

from agent.memory import OUTCOME_CAP, Looks
from player import corpus, senses

KINDS = ("floor", "wall", "door", "stairs", "grass", "water", "ledge", "counter", "sign", "person", "object", "text", "other")
MOVES = ("UP", "DOWN", "LEFT", "RIGHT")
ACTIONS = MOVES + ("A",)
NEAR_MIN = 0.75


def _majority(counts):
    (word, n), = counts.most_common(1)
    return word, n / sum(counts.values()), sum(counts.values())


class LookTable(Looks):
    # No super().__init__: Looks sets an attribute `counts` that would shadow the method; the rest of the Looks API (add, outcomes, says, members, link) is overridden.
    def __init__(self, path, run, *, min_trials=3, skip_run=None, crops=None):
        self.path, self.run, self.min_trials, self.skip_run = Path(path), run, min_trials, skip_run
        self.rows, self.by_run, self.kinds = {}, {}, {}  # by_run[(look, action)][run] -> Counter of outcomes; kinds[look] -> label rows in file order
        self.pairs = {}  # pairs[(look stood on, look ahead, action)][run] -> Counter: the same press counted by the cell it was made from
        self.crop_dir = Path(crops) if crops else self.path.parent / (self.path.stem + ".crops")
        self._known = {}  # (look, action) -> {(under, pair_only): what expect answered}, dropped when a press of that pair is counted: a route search asks for every cell of the place
        self._crops, self.version = None, 0  # version: bumped by every row taken (a belief cache keys on it)
        if self.path.exists():
            with self.path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("run") != skip_run: self._take(row)
                    except (json.JSONDecodeError, UnicodeError): continue

    def _take(self, row):
        label = row.get("label", "")
        if label == "same": return  # looks are never grouped
        head, sep, outcome = label.partition(":")
        if head == "kind" and row.get("source") == "guess" and not row.get("asked"): return  # an old eye's guess: no guessed kind names anything any more (the teacher's answers carry `asked`)
        old = self.rows.get(row["id"]); self.rows[row["id"]] = row; self.version += 1
        self._known.pop((row.get("look"), head), None)
        if head in ACTIONS and sep:  # direction rows: last wins, so the count moves by the n difference
            table, key = (self.pairs, (row["under"], row["look"], head)) if "under" in row else (self.by_run, (row["look"], head))
            by = table.setdefault(key, {}).setdefault(row.get("run", ""), Counter())
            by[outcome] += row.get("n", 1) - (old.get("n", 1) if old else 0)
        elif head == "kind" and outcome in KINDS or label in KINDS:  # a bare floor/wall is an old fact row, written from walking and bumping
            if old is None: self.kinds.setdefault(row["look"], []).append(row)

    def _append(self, row):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as stream: stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._take(row)
        return row

    # ---- the Looks API, without groups ----
    def members(self, look): return [look]
    def link(self, a, b, place, cell, step): return None
    def outcomes(self, look, direction): return self.counts(look, direction)
    def says(self, look): return (self.label(look) or (None,))[0]
    def add(self, look, label, place, cell, step):
        action, _, outcome = label.partition(":")
        return self.record(look, action, outcome, place=place, cell=cell, step=step) if action in ACTIONS else None

    # ---- outcomes ----
    def record(self, look, action, outcome, *, place, cell, step, tile=None, under=None):
        """One press toward `look`, counted for the look alone and, when the look stood on (`under`) is known, for the pair. `tile` (the 16 x 16 gray picture) is optional and only used to keep the look's crop."""
        if action not in ACTIONS: raise ValueError(f"unknown action {action!r}")
        if tile is not None: self._crop(look, tile)
        label, row = f"{action}:{outcome}", None
        for extra in ({}, *([{"under": under}] if under else [])):
            ident = f"{under}>{look}|{self.run}|{label}" if extra else f"{look}|{self.run}|{label}"; row = prev = self.rows.get(ident)
            n = prev.get("n", 1) if prev else 0
            if n < OUTCOME_CAP:
                row = self._append({"id": ident, "look": look, **extra, "label": label, "run": self.run, "place": place, "cell": list(cell), "step": step, "n": n + 1, "source": "measured"})
        return row

    def _by(self, look, action, under): return self.pairs.get((under, look, action), {}) if under else self.by_run.get((look, action), {})

    def _pooled(self, look, action, under=None):
        return sum(self._by(look, action, under).values(), Counter())

    def led_out(self, look, action):
        """Presses of `action` toward `look` that cut, over every run: a look that led out of a place before (a door mat's black edge) may lead out again."""
        return sum(c["cut"] for c in self._by(look, action, None).values())

    def counts(self, look, action, under=None):
        """This run's outcomes once they total min_trials; until then everything every run recorded."""
        mine = +self._by(look, action, under).get(self.run, Counter())
        return mine if sum(mine.values()) >= self.min_trials else +self._pooled(look, action, under)

    def expect(self, look, action, under=None, pair_only=False):
        """(majority outcome, its share, trials) once min_trials presses are counted: for the pair (look stood on, look) first, else for the look alone
        (`pair_only`: not for the look alone, which averages a mat's cuts into every wall bump)."""
        known = self._known.setdefault((look, action), {}); key = (under, pair_only)
        if key not in known: known[key] = self._expect(look, action, under, pair_only)
        return known[key]

    def _expect(self, look, action, under, pair_only):
        for u in ((under,) if under and pair_only else (under, None) if under else (None,)):
            counts = self.counts(look, action, u)
            if sum(counts.values()) >= self.min_trials: return _majority(counts)
        return None

    # ---- labels ----
    def label(self, look, teacher=False):
        """(kind, source) of the newest kind row for `look`: a measured or game one (guessed kinds in old stores are never taken). `teacher`: only the `kind:...` rows, not the bare
        wall/floor fact rows that walking and bumping wrote (those are blocked and moved counts under another name)."""
        rows = [r for r in self.kinds.get(look, []) if r["label"].startswith("kind:")] if teacher else self.kinds.get(look, [])
        if not rows: return None
        if rows[-1]["label"] in ("wall", "floor"):  # the fact rows vote: a stray last row (somebody stood there once) flips nothing, and a tie is a look that comes and goes,
            n = Counter(r["label"] for r in rows if r["label"] in ("wall", "floor"))  # a person who stood on a cell then left (vb23_1: Oak's look 2 wall, 2 floor, so never offered)
            return None if n["wall"] == n["floor"] else (n.most_common(1)[0][0], "measured")
        return rows[-1]["label"].removeprefix("kind:"), rows[-1].get("source", "measured")


    def tested(self, look):
        """Has this run pressed a direction toward a cell with this look? A look only an old guess named is not tested."""
        return any(self._by(look, m, None).get(self.run) for m in MOVES)

    # ---- near match (the slot: another body may replace this one, callers keep the signature) ----
    def _crop(self, look, tile):
        path = self.crop_dir / f"{look}.png"
        if path.exists(): return
        self.crop_dir.mkdir(parents=True, exist_ok=True); tile.convert("L").save(path)
        if self._crops is not None: self._crops[look] = np.asarray(tile.convert("L"))

    def _load_crops(self):
        if self._crops is None:
            self._crops = {p.stem: np.asarray(Image.open(p).convert("L")) for p in self.crop_dir.glob("*.png")} if self.crop_dir.exists() else {}
        return self._crops

    def near(self, tile, _skip=None):
        """(look, score) of the stored crop sharing the most identical pixels with `tile`, when that share is at least 0.75."""
        pic = np.asarray(tile.convert("L")); best = (None, 0.0)
        for look, crop in self._load_crops().items():
            if look == _skip or crop.shape != pic.shape: continue
            score = float((crop == pic).mean())
            if score > best[1]: best = (look, score)
        return best if best[1] >= NEAR_MIN else None

    def similar(self, a, b):
        """Share of identical pixels between the stored crops of looks `a` and `b` (1.0 for the same look), 0.0 below NEAR_MIN or when a crop is missing."""
        if a == b: return 1.0
        x, y = self._load_crops().get(a), self._load_crops().get(b)
        score = float((x == y).mean()) if x is not None and y is not None and x.shape == y.shape else 0.0
        return score if score >= NEAR_MIN else 0.0

    def unknown(self, looks):
        """The looks nothing is known about (no counts, no label, no near crop), in input order, each once."""
        out = []
        for look in dict.fromkeys(looks):
            if any(k[0] == look for k in self.by_run) or look in self.kinds: continue
            crop = self._load_crops().get(look)
            if crop is not None and self.near(Image.fromarray(crop), look): continue
            out.append(look)
        return out


# ---- store tools ----
def migrate(src, dst, force=False):
    """src -> dst without the `same` links; direction and fact rows get source 'measured'. src is only read. Returns the rows written, by kind."""
    src, dst = Path(src), Path(dst)
    if dst.exists() and not force: raise FileExistsError(f"{dst} exists; pass --force to replace it")
    out, kinds = [], Counter()
    for line in src.read_text(encoding="utf-8").splitlines():
        try: row = json.loads(line)
        except json.JSONDecodeError: continue
        if not isinstance(row, dict) or not isinstance(row.get("id"), str): continue
        label = row.get("label", "")
        if label == "same": kinds["same (dropped)"] += 1; continue
        head = label.partition(":")[0]
        kinds[head if head in ACTIONS else f"fact:{label}"] += 1
        out.append(json.dumps({**row, "source": row.get("source", "measured")}, ensure_ascii=False, separators=(",", ":")))
    dst.parent.mkdir(parents=True, exist_ok=True); dst.write_text("\n".join(out) + "\n", encoding="utf-8")
    return dict(kinds)


def migration_check(src, dst):
    """The migration is exact: rows written = rows read - same rows, and every (look, direction) count equals the old store's last-row count."""
    def read(path):
        rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)]
    old, new = read(src), read(dst)
    same = sum(r.get("label") == "same" for r in old)
    want = Looks(src, "check").outcome_counts  # the old store's own last-row-wins counts, ungrouped
    got = LookTable(dst, "check")
    keys = set(want) | {k for k in got.by_run if k[1] in MOVES}
    bad = [k for k in keys if +want.get(k, Counter()) != got._pooled(*k)]
    return {"rows_read": len(old), "same_rows": same, "rows_written": len(new), "rows_exact": len(new) == len(old) - same,
            "pairs": len(keys), "pairs_differing": len(bad), "counts_exact": not bad}


def agreement(table, min_trials=3):
    """Over every (look, action) with at least min_trials pooled trials: how many trials equal the majority outcome."""
    pairs = trials = agree = 0
    for look, action in table.by_run:
        counts = table._pooled(look, action); total = sum(counts.values())
        if total < min_trials: continue
        pairs += 1; trials += total; agree += counts.most_common(1)[0][1]
    return {"pairs": pairs, "trials": trials, "agree": agree, "rate": round(agree / trials, 4) if trials else None}


def fill_crops(table, runs=corpus.CORPUS):
    """Write the crop of every stored look that has none, from recorded corpus frames. Returns (found, wanted)."""
    want = {k[0] for k in table.by_run} | set(table.kinds)
    want -= set(table._load_crops())
    total, size = len(want), senses.CELL
    for run in runs:
        for _, frame, _ in corpus.steps(run):
            if not want: break
            for r, row in enumerate(senses.cells(frame)):
                for c, look in enumerate(row):
                    if look in want: table._crop(look, frame.crop((c * size, r * size, (c + 1) * size, (r + 1) * size))); want.discard(look)
    return total - len(want), total


def predict(src, runs=corpus.CORPUS):
    """Direction presses of the corpus: what `expect` said about the cell pressed toward, against what the press did. Once with the full store, once with the run's own rows left out."""
    table, out = LookTable(src, "predict"), {}
    for run in runs:
        held = LookTable(src, "predict", skip_run=run); rows = out.setdefault(run, {})
        for press in corpus.presses(run):
            if press.key not in senses.DIRS: continue
            dx, dy = senses.DIRS[press.key]; px, py = senses.PLAYER
            look = senses.cells(press.before)[py + dy][px + dx]
            got = senses.outcome(press.before, press.after, press.key, press.blank_seen)
            for mode, t in (("with_own_rows", table), ("without_own_rows", held)):
                for name in ("all", press.window):
                    r = rows.setdefault(f"{mode}/{name}", Counter()); r["presses"] += 1
                    ask = t.expect(look, press.key)
                    if ask: r["answered"] += 1; r["right"] += ask[0] == got
    total = {}
    for rows in out.values():
        for key, c in rows.items(): total.setdefault(key, Counter()).update(c)
    out["total"] = total
    return {run: {k: {**c, "coverage": round(c["answered"] / c["presses"], 4), "accuracy": round(c["right"] / c["answered"], 4) if c["answered"] else None} for k, c in rows.items()} for run, rows in out.items()}


def main(argv):
    cmd, flags = (argv[:1] or ["agree"])[0], set(argv[1:])
    src, dst = corpus.RUNS / "looks" / "pokemon_red.jsonl", corpus.RUNS / "looks" / "pokemon_red.v2.jsonl"
    result_path = Path(".tmp/v2/s2/looks.json")
    result = json.loads(result_path.read_text()) if result_path.exists() else {}
    if cmd == "migrate": result["migration"] = migrate(src, dst, "--force" in flags)
    elif cmd == "agree":
        result["agreement"] = agreement(LookTable(dst, "agree"))  # reported, not gated (D6)
        result["migration_check"] = migration_check(src, dst)
        if "prediction" not in result: result["prediction"] = predict(dst)  # slow (re-emulates the corpus); `predict` refreshes it
        faithful = result["prediction"]["total"]["without_own_rows/faithful"]
        result["gate"] = {"faithful_presses": faithful["presses"], "coverage": faithful["coverage"], "accuracy": faithful["accuracy"],
                          "migration_exact": result["migration_check"]["rows_exact"] and result["migration_check"]["counts_exact"]}
        result["gate"]["pass"] = result["gate"]["accuracy"] >= 0.95 and result["gate"]["migration_exact"]
        print(json.dumps(result["gate"], indent=1))
    elif cmd == "crops": result["crops"] = dict(zip(("found", "wanted"), fill_crops(LookTable(dst, "crops"))))
    elif cmd == "predict": result["prediction"] = predict(dst)
    else: sys.exit("usage: python -m player.looks migrate [--force] | agree | crops --corpus | predict --corpus")
    result_path.parent.mkdir(parents=True, exist_ok=True); result_path.write_text(json.dumps(result, indent=1))
    if cmd != "agree": print(json.dumps(result[{"migrate": "migration", "agree": "agreement", "crops": "crops", "predict": "prediction"}[cmd]], indent=1))


if __name__ == "__main__": main(sys.argv[1:])
