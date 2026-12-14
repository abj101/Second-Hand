"""Letters: a table from 8 x 8 glyph hashes to characters, learned by voting the teacher's readings against the frame, read with no model.
`python -m player.letters learn --corpus | score --corpus`  ->  .tmp/v2/s3/letters.jsonl, letters.json"""
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

SEED_ROWS, SEED_COLS = (14, 16), (1, 19)  # cold-start seed: the dialogue box's two text lines of Pokemon Red, columns 1-18
SLACK, FREQ, EDGE_N, KNOWN_SHARE = 2, 4, 20, .6  # line-vs-row length slack; a glyph seen in >= FREQ text frames counts as likely text; read() row threshold
CURSORS = "▼▶▲\x00"  # not text: the blinking cursor the teacher reads, and the two ligature tiles PK, MN that it reads as the four letters PKMN
DESYNC = .9  # a scored step needs this share of its confident glyphs to agree with RAM, else frame and RAM are different moments
OUT = Path(".tmp/v2/s3")


@dataclass
class Reading:
    text: str
    unknown: list[tuple[int, int]]
    lines: list[tuple[int, str]]


class Letters:
    def __init__(self, path=None):
        self.path, self.votes, self.seen, self.edge, self.lines = Path(path) if path else None, defaultdict(list), Counter(), Counter(), defaultdict(set)
        if self.path and self.path.exists():
            for line in self.path.open(encoding="utf-8"):
                row = json.loads(line); self.votes[row["glyph"]].append(row["char"])
                if row.get("line"): self.lines[row["glyph"]].add(row["line"])

    def vote(self, glyph, char, *, source, step, run="", line=None):
        """One vote for a glyph. A vote that names its text `line` counts once per line: the same line asked twice is not agreement (returns False).
        U+FFFD is never a vote: it is what a reader emits for a tile it could not decode, and stored it turns `e-acute` into `POK?MON` for every later run (audit A5)."""
        if char == "�": return False
        if line is not None:
            if line in self.lines[glyph]: return False
            self.lines[glyph].add(line)
        self.votes[glyph].append(char)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            row = {"glyph": glyph, "char": char, "source": source, "run": run, "step": step, **({"line": line} if line is not None else {})}
            with self.path.open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True

    def char(self, glyph):
        v = [c for c in self.votes.get(glyph, ()) if c != "�"]  # a replacement char is not a reading
        return v[0] if v and len(v) >= 2 and len(set(v)) == 1 else None

    def confident(self): return {g: self.char(g) for g in self.votes if self.char(g) is not None}

    def blank(self): return next((g for g, c in self.confident().items() if c == " "), None)

    def _bounds(self, row):
        """(lo, hi) of the row without its blank ends and its box-edge glyphs (seen at the screen edge in many text frames and not a known letter)."""
        edge = {self.blank()} | {g for g, n in self.edge.items() if n >= EDGE_N and not (self.char(g) or " ").isalnum()}
        lo, hi = 0, len(row)
        while lo < hi and row[lo] in edge: lo += 1
        while hi > lo and row[hi - 1] in edge: hi -= 1
        return lo, hi

    def _span(self, row):
        lo, hi = self._bounds(row)
        return row[lo:hi]

    def _fit(self, glyphs, text):
        """The stretch of text under glyphs: all of it when the lengths are within SLACK, else the window that >= 3 matching characters on one diagonal imply."""
        if abs(len(glyphs) - len(text)) <= SLACK: return text
        blocks = [m for m in SequenceMatcher(None, [self.char(g) or g for g in glyphs], list(text), autojunk=False).get_matching_blocks() if m.size]
        diag = [m.b - m.a for m in blocks]
        if sum(m.size for m in blocks) < 3 or max(diag) - min(diag) > SLACK: return None
        first, last = blocks[0], blocks[-1]
        window = text[max(0, first.b - first.a):last.b + last.size + len(glyphs) - last.a - last.size]
        return window if abs(len(window) - len(glyphs)) <= SLACK else None

    def _pins(self, glyphs, line, pad=False):
        """(glyph, char) pairs the alignment pins down: equal-length stretches between positions the table already knows. [] if the pair contradicts itself."""
        sm = SequenceMatcher(None, [self.char(g) or g for g in glyphs], list(line), autojunk=False)
        ops = sm.get_opcodes()
        pins = [(glyphs[i1 + k], line[j1 + k]) for n, (tag, i1, i2, j1, j2) in enumerate(ops) if tag == "replace" and i2 - i1 == j2 - j1
                and (pad or 0 < n < len(ops) - 1 and ops[n - 1][0] == ops[n + 1][0] == "equal")  # warm: only between two stretches the table already reads
                and not any(self.char(g) for g in glyphs[i1:i2]) for k in range(i2 - i1)
                if pad or line[j1 + k] != " " or 0 < j1 + k < len(line) - 1 and " " not in (line[j1 + k - 1], line[j1 + k + 1])]  # a known glyph in a stretch = misread or misaligned: skip it; a blank only counts between two letters (box edges and padding look blank)
        pins += [(glyphs[i1], line[j1:j2]) for n, (tag, i1, i2, j1, j2) in enumerate(ops) if tag == "replace" and i2 - i1 == 1 and j2 - j1 == 2
                 and line[j1] in "'’" and 0 < n < len(ops) - 1 and not self.char(glyphs[i1])]  # one tile drawn as an apostrophe pair ('t, 's, 'l): one glyph, two characters
        known = {g: c for g, c in zip(glyphs, line) if self.char(g) == c}
        g2c, c2g = defaultdict(set), defaultdict(set)
        for g, c in pins + list(known.items()): g2c[g].add(c); c2g[c].add(g)
        return [] if any(len(s) > 1 for s in (*g2c.values(), *c2g.values())) else pins

    def learn(self, grid, text, *, step, source="guess", run=""):
        lines = [l for t in ([text] if isinstance(text, str) else text) for l in t.replace("PKMN", "\x00\x00").split("\n") if l.strip()]
        texts = lines + [" ".join(l.strip() for l in lines)] * (len(lines) > 1)  # a box line may be a stretch of a longer reading
        cold, frame = not self.confident(), {g for row in grid for g in row}
        for g in frame: self.seen[g] += 1
        for row in grid:
            for g in {row[0], row[-1]}: self.edge[g] += 1
        # cold-start seed: with an empty table, only rows 14 and 16 (the dialogue box's two text lines), columns 1-18, and each line padded to 18
        rows = SEED_ROWS if cold else [r for r, row in enumerate(grid) if 2 * sum(self.char(g) is not None or self.seen[g] >= FREQ for g in row) >= len(row)]
        cast = []
        for t in texts:
            best = []
            for r in rows:
                if cold: span, fit = grid[r][SEED_COLS[0]:SEED_COLS[1]], (t.rstrip().ljust(18) if len(t.rstrip()) <= 18 else None)
                else: span = self._span(grid[r]); fit = self._fit(span, t.strip()) if span else None
                if fit and len(set(span)) > 1 and (pins := self._pins(span, fit, cold)): best.append((len(pins), pins))
            if best and [b[0] for b in best].count(max(best)[0]) == 1: cast += max(best)[1]  # a tie between rows is ambiguous: vote nothing
        cast = [(g, c) for g, c in dict.fromkeys(cast) if c not in CURSORS and c != "�"]  # one vote per (glyph, char) per frame
        for g, c in cast: self.vote(g, c, source=source, step=step, run=run)
        return len(cast)

    def blanks(self, grid):
        """([(line with `_` for every unknown glyph, [those glyphs])], hard): the lines of rows the table mostly reads that still hold unknown glyphs, blanks
        a minority of their characters; `hard`: some such row has as many unknown glyphs as known characters (a fill-in-the-blank cannot carry it)."""
        fill, hard = [], False
        for row in grid:
            if sum(self.char(g) is not None for g in row) < KNOWN_SHARE * len(row): continue
            span = self._span(row); unknown = [g for g in span if self.char(g) is None]
            if not unknown: continue
            if len(unknown) < sum(self.char(g) not in (None, " ") for g in span): fill.append(("".join(self.char(g) or "_" for g in span), unknown))
            else: hard = True
        return fill, hard

    def read(self, grid):
        out, unknown = [], []
        for r, row in enumerate(grid):
            chars = [self.char(g) for g in row]
            if sum(c is not None for c in chars) < KNOWN_SHARE * len(row): continue
            text = "".join(c or "?" for c in chars).strip()
            if text: out.append((r, text)); unknown += [(r, c) for c, ch in enumerate(chars) if ch is None]
        return Reading("\n".join(t for _, t in out), unknown, out)


# ---- corpus: learn from the recorded perceiver readings, score against RAM ----
def samples(run):
    """[(step, glyph grid, text)] for perceiver replies whose JSON has non-empty text. The grid is of the image the teacher was shown
    (calls.jsonl images, 4x nearest upscale of the 160 x 144 frame): the recorded frame of the same step is often a different moment."""
    from PIL import Image
    from player import corpus, senses
    out, root = [], corpus.RUNS / run
    for line in (root / "calls.jsonl").open(encoding="utf-8"):
        call = json.loads(line)
        try: text = json.loads(call["response"]).get("text") if call.get("role") == "perceiver" and call.get("response") else None
        except (ValueError, AttributeError): continue
        path = root / "images" / call["images"][0]["path"] if text and call.get("images") else None
        if path and path.exists(): out.append((call["step"], senses.glyphs(Image.open(path).convert("RGB").resize((160, 144), Image.NEAREST)), text))
    return out


def learn_runs(table, runs, cache=None):
    """Walk runs in order into `table`; returns {n: text frames taken until n letters were confident} for n = 30, 40."""
    frames, reached = 0, {}
    for run in runs:
        for step, grid, text in (cache or {}).get(run) or samples(run):
            frames += 1
            table.learn(grid, text, step=step, run=run)
            for n in (30, 40): reached.setdefault(n, frames) if len(table.confident()) >= n else None
    return reached


TOKENS = ("PK", "MN", "'d", "'l", "'s", "'t", "'v", "'r", "'m")  # one tile, several characters in RAM's decoding: columns shift, lines skipped


def ram_rows(truth, grid):
    """{screen row: RAM text line}, or None when the offset is not unique. screen_text is stripped at both ends, so the first line
    lost its leading blanks (kept only when it starts with a box border '?') and the offset is the one that puts its blank lines on uniform frame rows."""
    lines = truth["screen_text"].split("\n")
    uniform = [len(set(row)) == 1 for row in grid]
    offsets = [o for o in range(18 - len(lines) + 1) if all(uniform[o + i] for i, l in enumerate(lines) if not l.strip())]
    if len(offsets) != 1: return None
    return {offsets[0] + i: l for i, l in enumerate(lines) if i or l.startswith("?")}


def recorded(run):
    from player import corpus
    for step, frame, truth in corpus.steps(run): yield "recorded", step, frame, truth


def replayed(run):
    """The same moments re-emulated: frame and RAM (S0a's decoding, digits and punctuation included) are one instant, tagged faithful | diverged (D5)."""
    from player import corpus
    for press in corpus.presses(run): yield press.window, press.step, press.after, press.ram_after


def score_pairs(table, pairs, run="", sync=True):
    """{tag: (seen chars, {(glyph, ram char): n}, exact-row counts, step counts, misses)} over (tag, step, frame, truth) pairs. `sync`: drop steps whose
    frame and RAM are different moments (recorded frames only; a replayed pair is one instant)."""
    from player import senses
    conf, res = table.confident(), {}
    for tag, step, frame, truth in pairs:
        seen, pos, rows, out, bad = res.setdefault(tag, (set(), Counter(), Counter(), Counter(), []))
        shown = senses.layout(frame) != "open"
        if truth["text_box"] != shown and (truth["text_box"] or shown): out["box_disagree"] += 1; continue
        if not truth["text_box"]: continue
        grid = senses.glyphs(frame)
        ram = ram_rows(truth, grid)
        if ram is None: out["unaligned"] += 1; continue
        plain = {r: l for r, l in ram.items() if not any(t in l for t in TOKENS)}
        here = Counter((g, want) for r, l in plain.items() for c, g in enumerate(grid[r]) if g in conf and (want := l[c] if c < len(l) else " ") != "?")
        if sync and sum(n for (g, w), n in here.items() if conf[g] == w) < DESYNC * sum(here.values()): out["desync"] += 1; continue
        out["scored_steps"] += 1
        pos.update(here)
        seen.update(ch for l in plain.values() for ch in l if ch != "?")
        for r, l in plain.items():  # exact rows: the interior of the row (blank ends and box edges trimmed), every glyph known, every RAM character mapped
            lo, hi = table._bounds(grid[r])
            if lo >= hi or any(g not in conf for g in grid[r][lo:hi]): continue
            want = l.ljust(20)[lo:hi]
            if "?" in want: rows["unmapped"] += 1; continue
            got = "".join(conf[g] for g in grid[r][lo:hi])
            rows["checked"] += 1; rows["exact"] += got == want
            if got != want and len(bad) < 15: bad.append([run, step, r, got, want])
    return res


def _replay_score(args):
    path, run = args
    return run, score_pairs(Letters(path), replayed(run), run, sync=False)


def metrics(table, seen, pos, rows, out, bad):
    conf = table.confident()
    known, by_ram = set(conf.values()), defaultdict(Counter)
    for (g, want), n in pos.items(): by_ram[g][want] += n
    wrong = {g: {"table": conf[g], "ram": dict(c.most_common(3))} for g, c in by_ram.items() if c.most_common(1)[0][0] != conf[g] and sum(c.values()) >= 5}
    kind = {"letters": str.isalpha, "digits": str.isdigit, "punctuation": lambda c: not c.isalnum()}
    cov = {k: (len([c for c in seen if f(c) and c in known]), len([c for c in seen if f(c)])) for k, f in kind.items()}
    return {"coverage": round(len(seen & known) / len(seen), 4) if seen else None, "chars_in_ram": len(seen), "missing": sorted(seen - known),
            "coverage_by_kind": {k: f"{a}/{b}" for k, (a, b) in cov.items()}, "wrong_glyphs": wrong,
            "disagreement_share": {conf[g]: round(1 - c[conf[g]] / sum(c.values()), 3) for g, c in by_ram.items() if c[conf[g]] < sum(c.values())},
            "exact_rows": dict(rows), "exact_row_misses": bad[:15], "steps": dict(out)}


def main(argv):
    from player import corpus
    if argv[:1] not in (["learn"], ["score"]) or "--corpus" not in argv: sys.exit("usage: python -m player.letters learn|score --corpus")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "letters.jsonl"
    if argv[0] == "learn":
        path.unlink(missing_ok=True)
        table = Letters(path)
        reached = learn_runs(table, corpus.CORPUS)
        print(json.dumps({"confident": len(table.confident()), "frames_to": reached, "votes": sum(map(len, table.votes.values()))}))
        return
    from concurrent.futures import ProcessPoolExecutor
    table, conf = Letters(path), Letters(path).confident()
    got = defaultdict(lambda: (set(), Counter(), Counter(), Counter(), []))
    per_run = {}
    for run in corpus.CORPUS:
        for tag, (s_, p, o, n, b) in score_pairs(table, recorded(run), run).items():
            per_run[run] = s_
            got[tag][0].update(s_); got[tag][1].update(p); got[tag][2].update(o); got[tag][3].update(n); got[tag][4].extend(b)
    with ProcessPoolExecutor() as pool:  # the replay re-emulates every press: one process per run
        for run, res in pool.map(_replay_score, [(path, r) for r in corpus.CORPUS]):
            for tag, (s_, p, o, n, b) in res.items():
                got["replay_" + tag][0].update(s_); got["replay_" + tag][1].update(p); got["replay_" + tag][2].update(o); got["replay_" + tag][3].update(n); got["replay_" + tag][4].extend(b)
    sources = {tag: metrics(table, *v) for tag, v in got.items()}
    known = set(conf.values())
    table_rows = [{"char": c, "glyphs": [g for g, v in conf.items() if v == c], "votes": sum(len(table.votes[g]) for g, v in conf.items() if v == c),
                   "ram_seen": {t: (1 if c in v[0] else 0) for t, v in got.items()}} for c in sorted(known | set().union(*(v[0] for v in got.values())))]
    cache = {r: samples(r) for r in corpus.CORPUS}
    loro = {}
    for held in corpus.CORPUS:
        t = Letters()
        learn_runs(t, [r for r in corpus.CORPUS if r != held], cache)
        miss = sorted(c for c in per_run[held] if c not in set(t.confident().values()))
        loro[held] = {"coverage": round(1 - len(miss) / len(per_run[held]), 4) if per_run[held] else None, "missing": miss}
    result = {"sources": sources, "table": table_rows, "leave_one_run_out": loro}
    (OUT / "letters.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(sources, ensure_ascii=False, indent=1))
    print("loro", {k: v["coverage"] for k, v in loro.items()})


if __name__ == "__main__": main(sys.argv[1:])
