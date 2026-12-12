"""Watchers: readouts (bars, numbers, names, menu rows) that the teacher names once per screen layout and code reads on every later frame, no model.
  python -m player.watch score   -> .tmp/v3/p1/watch.json   (offline, zero model calls: bars and digits of recorded battles against RAM)"""
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from player import teacher
from player.card import _key, menu
from player.letters import KNOWN_SHARE

LOW, MISS, NAMINGS, PAIR = .25, 3, 3, .10  # own health below LOW wakes; a watcher failing MISS frames in a row is dropped; naming calls per layout (the first sight's included); health number vs bar tolerance
NUMBER = re.compile(r"(?:[L¥]\s?)?\d(?:[\d?]*\d)?(?:\s*/\s*\d(?:[\d?]*\d)?)?")  # a '?' inside is a glyph the table does not know: that run cannot be read (one at an end is a panel border)
WORD = re.compile(r"[A-Za-zé][A-Za-zé.'-]{2,}(?: [A-Za-zé][A-Za-zé.'-]+)?")


@dataclass
class Reading:
    kind: str; owner: str; label: str; value: object  # value: bar fill (0-1) | (digits, max or None) | text | [menu row names]


# ---- candidates and reads, from pixels and the letter table only ----
def bars(frame, min_len=16):
    """Every outlined horizontal bar on the frame: [((x0, y0, x1, y1), fill fraction)].
    Ported from the r24 bar_fill (git show 9a70953^:agent/observer.py, within 1 px of RAM on 61/61 frames), which took one box; this scans the whole frame.
    A bar: top and bottom lines of one colour over the same columns (>= min_len px), 2-6 rows apart, end caps of that colour on the rows between,
    an interior row that is a fill run then an empty run (at most one colour change). Fill = interior pixels before the colour change.
    # horizontal left-to-right single-colour bars; vertical, segmented and gradient bars are not found."""
    a = np.asarray(frame.convert("RGB")).astype(np.int64); key = (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2]
    runs = {}
    for y, row in enumerate(key):
        x = 0
        while x < len(row):
            e = x
            while e + 1 < len(row) and row[e + 1] == row[x]: e += 1
            if e - x + 1 >= min_len: runs[(y, x, e)] = row[x]
            x = e + 1
    found = []
    for (y, l, r), c in runs.items():
        if l == 0 or r == key.shape[1] - 1: continue
        for k in range(2, 7):
            if runs.get((y + k, l, r)) != c or not all(key[i, l - 1] == c and key[i, r + 1] == c for i in range(y + 1, y + k)): continue
            inner = key[y + 1, l:r + 1]; changes = np.flatnonzero(inner[1:] != inner[:-1])
            if len(changes) > 1: break
            if not len(changes) and inner[0] == key[y - 1, l]: break  # a hollow box (a text box's border), not a bar; a bar at 0% is not drawn
            fill = float(changes[0] + 1) / len(inner) if len(changes) else 1.0
            found.append(((l, y, r + 1, y + k + 1), fill)); break
    kept = []
    for box, fill in sorted(found, key=lambda f: f[0][0] - f[0][2]):  # longest first; a bar inside a kept one's rows and columns is its echo
        if not any(box[0] < k[0][2] and k[0][0] < box[2] and box[1] < k[0][3] and k[0][1] < box[3] for k in kept): kept.append((box, fill))
    return kept


def _text(s, r): return "".join(s.letters.char(g) or "?" for g in s.view.glyphs[r])


def _rows(s):
    """Glyph rows the table reads (at least KNOWN_SHARE of the columns known), as {row: text with '?' for unknown glyphs}."""
    out = {}
    for r, row in enumerate(s.view.glyphs):
        if sum(s.letters.char(g) is not None for g in row) >= KNOWN_SHARE * len(row): out[r] = _text(s, r)
    return out


def _num(text): return tuple(int(n) for n in re.findall(r"\d+", text)[:2]) if "/" in text else (int(re.search(r"\d+", text).group()), None)


def candidates(s):
    """Everything on this frame a watcher could read: [{"kind", "where", "text"}]; where is a pixel box (bar), (row, start, end) in glyphs (number, name), or None (menu)."""
    out, rows, found = [], _rows(s), bars(s.frame)
    out += [{"kind": "bar", "where": box, "text": ""} for box, _ in found]
    for r, text in rows.items():
        out += [{"kind": "number", "where": (r, m.start(), m.end()), "text": m.group().strip()} for m in NUMBER.finditer(text) if "?" not in m.group()]
    for (x0, y0, x1, y1), _ in found:  # a name stands up to 3 glyph rows above its bar, over the bar's panel
        for r in range(max(0, y0 // 8 - 3), y0 // 8):
            out += [{"kind": "name", "where": (r, m.start(), m.end()), "text": m.group()} for m in WORD.finditer(rows.get(r, "")) if x0 // 8 - 3 <= m.start() <= x1 // 8 + 1]
    names = [e[2] for e in menu(s)[1] if _key(e[2])]
    if names: out.append({"kind": "menu", "where": None, "text": ", ".join(names)})
    return out


def same(a, b):
    """Is candidate or watcher `b` the readout `a` points at, on another frame of the layout?"""
    if a["kind"] != b["kind"]: return False
    if a["kind"] == "menu": return True
    if a["kind"] == "bar": return abs(a["where"][0] + a["where"][2] - b["where"][0] - b["where"][2]) <= 8 and abs(a["where"][1] - b["where"][1]) <= 4
    (r, s0, e0), (q, s1, e1) = a["where"], b["where"]
    if a["kind"] == "number": return r == q and abs((e0 - s0) - (e1 - s1)) <= 1 and (abs(s0 - s1) <= 1 or abs(e0 - e1) <= 1)  # digits are right-aligned: the end holds; a dropped digit changes the length
    return r == q and abs(s0 - s1) <= 1


def panel(bar, number):
    """Does the digit run (row, start, end) sit in the bar's panel: the bar's columns widened by 4 glyphs, its rows to 3 glyphs below?"""
    (x0, y0, x1, y1), (r, s0, e0) = bar, number
    return x0 - 32 <= e0 * 8 and s0 * 8 <= x1 + 8 and y0 - 8 <= r * 8 + 8 and r * 8 <= y1 + 24


def fraction(r):
    """Health as 0-1 from a reading, or None."""
    if r.kind == "bar": return r.value
    if r.kind == "number" and r.value[1]: return r.value[0] / r.value[1]


def status(rs, drops=None):
    """One card line from this frame's readings: 'You: health 18/23; enemy PIDGEY health 40%; moves: TACKLE -30%, GROWL'."""
    def item(r): return f"{r.label} " + (f"{round(100 * r.value)}%" if r.kind == "bar" else "/".join(str(v) for v in r.value if v is not None))
    parts = []
    for owner in ("you", "enemy"):
        items = [item(r) for r in sorted((r for r in rs if r.owner == owner and r.kind in ("bar", "number") and r.label in ("health", "level", "money")), key=lambda r: r.kind != "number")]
        name = next((r.value for r in rs if r.owner == owner and r.kind == "name" and r.label == "name"), "")
        if owner == "you" and items: parts.append("You: " + ", ".join(items))
        if owner == "enemy" and (items or name): parts.append(" ".join(filter(None, ["enemy", name, ", ".join(items)])))
    for r in rs:
        if r.kind == "menu" and r.label == "move":
            parts.append("moves: " + ", ".join(m + (f" {round(-100 * sum(drops[m]) / len(drops[m]))}%" if drops and drops.get(m) else "") for m in r.value))
    return "; ".join(parts)[:220]


class Watchers:
    """Per layout: the readouts the teacher named (guesses, <run>/watchers.jsonl). `see` asks at most NAMINGS times per layout; `read` is code only."""
    def __init__(self, folder, run):
        self.folder, self.run = Path(folder), run
        self.named, self.asked, self.calls = defaultdict(list), defaultdict(list), Counter()
        self.drops = defaultdict(list)  # move -> enemy health drops measured so far (fractions of the enemy bar; negative: it healed)

    def _log(self, name, row):
        self.folder.mkdir(parents=True, exist_ok=True)
        with (self.folder / name).open("a", encoding="utf-8") as f: f.write(json.dumps({**row, "run": self.run}, ensure_ascii=False) + "\n")

    def label(self, layout, kind="menu"):
        return next((w["label"] for w in self.named[layout] if w["kind"] == kind and not w.get("dropped")), None)

    def see(self, s, model):
        """The teacher's first sight of a layout (its kind and its readouts in one call), then one call per batch of new candidates, at most NAMINGS per layout."""
        layout = s.view.layout
        if layout == "open": s.readings, s.status, s.battle = [], "", False; return
        fresh = [c for c in candidates(s) if not any(same(c, k) for k in self.asked[layout])]
        new = layout not in s.layouts
        if new or fresh and self.calls[layout] < NAMINGS:
            self.calls[layout] += 1
            kind, names = teacher.label_layout(model, boxed(s.frame, fresh) if fresh else s.frame, [f"{c['kind']}" + (f' "{c["text"]}"' if c["text"] else "") + (f" ({place(c)})" if c["where"] else "") for c in fresh])
            if new: s.layouts[layout] = kind
            self.asked[layout] += fresh
            for n, (owner, lab) in names.items():
                if 1 <= n <= len(fresh):
                    w = {**fresh[n - 1], "owner": owner, "label": lab, "miss": 0}; self.named[layout].append(w)
                    self._log("watchers.jsonl", {"layout": layout, "kind": w["kind"], "where": w["where"], "owner": owner, "label": lab, "source": "guess", "step": s.step})
        self.owners(s, model)
        s.battle = s.layouts.get(layout) == "battle" and len(self.pair(layout)[1]) == 2  # the teacher's guess, held only with its measured sign: two health bars drawn alike
        s.readings = self.read(s); s.status = status(s.readings, self.drops)

    def pair(self, layout):
        """(the health bars named on this layout, the two of them drawn alike or []): the two sides' bars share a width; the rest are box borders the teacher took for bars."""
        health = [w for w in self.named[layout] if w["kind"] == "bar" and w["label"] == "health" and not w.get("dropped")]
        widths = Counter(w["where"][2] - w["where"][0] for w in health)
        return health, next(([w for w in health if w["where"][2] - w["where"][0] == n] for n, c in widths.items() if c == 2), [])

    def owners(self, s, model):
        """Which of two health bars is the player's: asked as a two-way question on the two bars alone, because the naming call (a dozen readouts at once) swaps them.
        The health numbers in each bar's panel take their bar's owner. Once per layout."""
        layout = s.view.layout
        health, pair = self.pair(layout)
        if len(pair) != 2 or self.calls[layout, "owner"]: return
        for w in health:
            if w not in pair: self._drop(layout, w, "not one of the two matching health bars")
        self.calls[layout, "owner"] += 1
        mine = teacher.which(model, boxed(s.frame, pair), "Two health bars are boxed and numbered 1 and 2. Which one belongs to what the player controls (the creature seen from behind, in the lower panel)?")
        if mine not in (1, 2): return
        for i, w in enumerate(pair, 1): w["owner"] = "you" if i == mine else "enemy"
        for w in self.named[layout]:
            mate = next((b for b in pair if w["kind"] == "number" and w["label"] == "health" and panel(b["where"], w["where"])), None)
            if mate: w["owner"] = mate["owner"]
        for w in pair: self._log("watchers.jsonl", {"layout": layout, "kind": "bar", "where": w["where"], "owner": w["owner"], "label": "health", "source": "guess", "by": "owner question"})

    def read(self, s):
        """Every live watcher of this frame's layout, read: [Reading]. A watcher that cannot be read on MISS frames in a row is dropped; so is a health pair that disagrees."""
        layout, live = s.view.layout, [w for w in self.named[s.view.layout] if not w.get("dropped")]
        if not live: return []
        got, found = [], bars(s.frame) if any(w["kind"] == "bar" for w in live) else []
        rows = _rows(s) if any(w["kind"] in ("number", "name") for w in live) else {}
        entries = [e[2] for e in menu(s)[1] if _key(e[2])] if any(w["kind"] == "menu" for w in live) else []
        for w in live:
            if w["kind"] == "bar": v = next((f for b, f in found if same({"kind": "bar", "where": b}, w)), None)
            elif w["kind"] == "menu": v = entries or None
            else:
                at = next((m for r, t in rows.items() for m in (NUMBER if w["kind"] == "number" else WORD).finditer(t)
                           if same({"kind": w["kind"], "where": (r, m.start(), m.end())}, w) ), None)
                v = None if at is None or "?" in at.group() else _num(at.group()) if w["kind"] == "number" else at.group()
            w["miss"] = 0 if v is not None else w["miss"] + 1
            if w["miss"] >= MISS: self._drop(layout, w, "unreadable"); continue
            if v is not None: got.append((w, Reading(w["kind"], w["owner"], w["label"], v)))
        for w in live:  # a health number must sit in a health bar's panel and agree with it
            if w["kind"] != "number" or w["label"] != "health" or w.get("dropped"): continue
            mates = [b for b in live if b["kind"] == "bar" and b["label"] == "health" and b["owner"] == w["owner"] and not b.get("dropped") and panel(b["where"], w["where"])]
            fills = [r.value for b, r in got if b in mates and r.kind == "bar"]; frac = next((fraction(r) for b, r in got if b is w), None)
            if not mates or frac is not None and fills and abs(frac - fills[0]) > PAIR:
                self._drop(layout, w, "no bar in its panel" if not mates else "disagrees with its bar")
                for b in mates: self._drop(layout, b, "disagrees with its number")
        return [r for w, r in got if not w.get("dropped")]

    def _drop(self, layout, w, why):
        if w.get("dropped"): return
        w["dropped"] = True
        self._log("watchers.jsonl", {"layout": layout, "kind": w["kind"], "where": w["where"], "dropped": True, "reason": why})

    def log_move(self, step, move, enemy, enemy_drop, own_drop):
        """One measured use of a move: the drops of the enemy's and the own health bar (fractions) across the round."""
        if enemy_drop is not None: self.drops[move].append(enemy_drop)
        self._log("moves.jsonl", {"step": step, "move": move, "enemy": enemy, "enemy_drop": enemy_drop, "own_drop": own_drop})


def place(c):
    """Where a candidate sits on the 160 x 144 screen, in words ('top left'): the teacher names the owner of a readout by whose panel it is in, and a small model gets that wrong without the position."""
    x, y = (c["where"][0], c["where"][1]) if c["kind"] == "bar" else (c["where"][1] * 8, c["where"][0] * 8)
    return ("top" if y < 72 else "bottom") + (" left" if x < 80 else " right")


def boxed(frame, fresh):
    """The frame at 4x with every candidate boxed and numbered (a menu has no box: it is named in the question)."""
    img = frame.convert("RGB").resize((frame.width * 4, frame.height * 4), Image.NEAREST); d = ImageDraw.Draw(img)
    for n, c in enumerate(fresh, 1):
        w = c["where"]
        if w is None: continue
        box = w if c["kind"] == "bar" else (w[1] * 8, w[0] * 8, w[2] * 8, w[0] * 8 + 8)
        x0, y0, x1, y1 = (v * 4 for v in box); d.rectangle((x0 - 2, y0 - 2, x1 + 2, y1 + 2), outline="red", width=2); d.text((x0, max(0, y0 - 14)), str(n), fill="red")
    return img


def health(rs, owner):
    """The health of owner ('you' | 'enemy') on this frame as 0-1, preferring the exact digits to the bar; None when no watcher reads it."""
    mine = sorted((r for r in rs if r.owner == owner and r.label == "health"), key=lambda r: r.kind != "number")
    return next((f for r in mine if (f := fraction(r)) is not None), None)


# ---- scoring against RAM (python -m player.watch score): the only place of this module that reads RAM ----
HP_CAP = 0x63
FRAMES, PRESSES, BAR_PX, NEED = 60, 14, 1, {"bar_found": .95, "bar_within_1px": .98, "digits": .95}  # thresholds of the P1 offline gate
OUT = Path(".tmp/v3/p1/watch.json")


def battle_starts(runs=None):
    """[(label, state path)]: the checkpoints of recorded runs whose truth row at (or just after) the checkpoint is in a battle, then the s8 scenario's state."""
    from player import corpus
    root, out = corpus.RUNS, []
    for run in sorted(p.name for p in root.iterdir() if (p / "truth.jsonl").exists()) if runs is None else runs:
        battle = {r["step"] for r in corpus._rows(root / run / "truth.jsonl") if r.get("battle")}
        for mark in sorted(int(p.name) for p in (root / run / "checkpoint").glob("??????") if p.name.isdigit() and (p / "pyboy.state").exists()):
            if mark in battle or mark + 1 in battle: out.append((f"{run}@{mark}", root / run / "checkpoint" / f"{mark:06d}" / "pyboy.state"))
    s8 = root / "m1_r39_boot/checkpoint/000235/pyboy.state"
    return out + ([("s8_wild_battle", s8)] if s8.exists() else [])


def digits(table, frame, bar):
    """The (hp, max) digits the letter table reads in the panel of `bar` on this frame, or None when no run of known glyphs sits there."""
    from player import senses
    grid = senses.glyphs(frame)
    for r, row in enumerate(grid):
        if sum(table.char(g) is not None for g in row) < KNOWN_SHARE * len(row): continue
        text = "".join(table.char(g) or "?" for g in row)
        for m in NUMBER.finditer(text):
            if "/" in m.group() and "?" not in m.group() and panel(bar, (r, m.start(), m.end())): return _num(m.group())


def score(table, starts, press=("A",) * PRESSES):
    """Load each battle start, press the scripted keys (no model), and at every settled frame still in battle compare the bars and the own digits with RAM. Returns the gate's result."""
    from agent.env_pyboy import PyBoyEnv
    from agent.observer import wait_settled
    from scripts.truth_pokered import read
    env, frames, own_bar, enemy_bar, digit = PyBoyEnv(), [], Counter(), Counter(), Counter()
    try:
        for label, state in starts:
            env.load(str(state)); wait_settled(env)
            for i in range(len(press) + 1):
                ram = read(env)
                if not ram.get("battle"): break
                if "hp" not in ram: sys.exit("QUESTION: scripts.truth_pokered.read has no hp / max_hp / enemy_hp / enemy_max_hp yet (P0's RAM fields are not merged)")
                frame = env.screenshot(); found = bars(frame); tiles = [env.ram(0xC3A0 + k) for k in range(360)]  # the screen's tile ids: 0x63 is the left cap of a drawn HP bar
                row = {"start": label, "press": i}
                for who, hp, mx in (("own", ram["hp"], ram["max_hp"]), ("enemy", ram["enemy_hp"], ram["enemy_max_hp"])):
                    if not mx or HP_CAP not in (tiles[:140] if who == "enemy" else tiles[140:]): continue  # that side's HP bar is not on screen (intro, faint, text): nothing to find
                    box = next((b for b in found if b[0][2] - b[0][0] == 48 and (b[0][0] >= 80 and b[0][1] >= 56) == (who == "own")), None)  # the game's HP bar is 48 px; the own one is lower right
                    want = (hp * 48 // mx or (hp > 0)) if hp else 0  # the game's pixel count: floor(48 hp / max), one pixel while alive
                    got = None if box is None else round(box[1] * (box[0][2] - box[0][0]))
                    (own_bar if who == "own" else enemy_bar).update(total=1, found=got is not None, close=got is not None and abs(got - want) <= BAR_PX)
                    row[who] = {"hp": hp, "max": mx, "want_px": int(want), "got_px": got}
                    if who == "own" and box is not None and (d := digits(table, frame, box[0])):
                        digit.update(total=1, equal=d[0] == hp); row["digits"] = list(d)
                frames.append(row)
                if i < len(press):
                    env.press(press[i], 16); wait_settled(env)
    finally: env.close()
    rate = lambda c, k, n="total": round(c[k] / c[n], 4) if c[n] else 0.0
    bar_found = rate(own_bar + enemy_bar, "found"); within = round((own_bar["close"] + enemy_bar["close"]) / max(1, own_bar["found"] + enemy_bar["found"]), 4)
    result = {"frames": len(frames), "starts": len(starts), "bar_found": bar_found, "bar_within_1px": within, "digits": rate(digit, "equal"), "digit_frames": digit["total"],
              "own": dict(own_bar), "enemy": dict(enemy_bar), "model_calls": 0, "rows": frames}
    result["pass"] = len(frames) >= FRAMES and bar_found >= NEED["bar_found"] and within >= NEED["bar_within_1px"] and result["digits"] >= NEED["digits"]
    return result


def main(argv):
    if argv != ["score"]: sys.exit("usage: python -m player.watch score")
    from player.letters import Letters
    from player.letters import OUT as LETTERS
    table = Letters(LETTERS / "letters.jsonl")
    if not table.confident(): sys.exit("no letter table: run python -m player.letters learn --corpus first")
    starts = battle_starts(); print(f"{len(starts)} battle starts")
    result = score(table, starts); OUT.parent.mkdir(parents=True, exist_ok=True); OUT.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}))
    return 0 if result["pass"] else 1


if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
