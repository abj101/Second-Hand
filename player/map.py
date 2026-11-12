"""Where things are: one coordinate frame per connected area, exits only at measured scene cuts, names only from game text.

`Map` takes no model and never reads RAM. Scoring (`python -m player.map score`) is the only code here that does, through `player.corpus`.
"""
import json
import re
import sys
from collections import Counter, deque
from dataclasses import asdict, dataclass
from pathlib import Path

from bench.executor import DELTA
from player.senses import COLS, PLAYER, ROWS

MIN_OVERLAP, AGREE = 20, 0.8  # a view matches a known area when >= 20 of its cells are stored there and >= 80% of those agree at one offset
GONE_VIEWS = 24  # a tracked thing missing from its on-screen cell this many views in a row is dropped
LABELLED = ("sign", "door", "stairs", "person", "object")
NAME = re.compile(r"[A-Z0-9 .'!?\-é�]{3,18}")  # capitals (the game's own 'POKéMON' included); needs a letter, checked below


@dataclass
class Exit:
    area: str; pos: tuple; dir: str; to_area: str; to_pos: tuple; step: int; source: str = "measured"; n: int = 1


@dataclass
class Thing:
    id: str; area: str; pos: tuple; look: str; kind: str | None; source: str; seen: int


class _Area:
    def __init__(self, ident):
        self.id, self.name = ident, None  # name: what game text last called this area; applies to cells first seen from now on
        self.cells, self.names = {}, {}  # (x, y) -> look; (x, y) -> region name
        self.walked, self.blocked = set(), set()  # cells stood on; (x, y, dir) edges a press bounced off


class Map:
    def __init__(self, folder, looks=None):
        """`folder`: the run's memory/ folder. `looks`: an optional player.looks.LookTable (labels and `expect` for passability and things)."""
        self.folder, self.looks = Path(folder), looks
        self.areas, self.exit_list, self.tracked, self.origin = {}, [], {}, (0, 0)
        self.area, self.pos, self.facing, self.view, self.step, self.arrived = None, (0, 0), "DOWN", None, 0, False

    # ---- areas and cells ----
    def _mint(self):
        ident = f"a{len(self.areas) + 1}"; self.areas[ident] = _Area(ident)
        return ident

    def _here(self): return self.areas[self.area]

    def _cell(self, c, r): return (self.pos[0] + c - PLAYER[0], self.pos[1] + r - PLAYER[1])

    def see(self, view, step, tracks=()):
        """Store each visible cell's look. `tracks`: (id, (col, row)) of tracker tracks on screen; those cells and the player's are sprites, not tiles."""
        if self.area is None: self._start(self._mint(), tuple(view.pos), view)
        area, sprites, new = self._here(), {tuple(at) for _, at in tracks} | {PLAYER}, 0
        self.view, self.step = view, step
        if view.layout != "open": return 0  # a box (dialogue, menu, battle) covers tiles: nothing on this screen is a cell look
        for r in range(ROWS):
            for c in range(COLS):
                if (c, r) in sprites: continue
                at = self._cell(c, r)
                if at not in area.cells:
                    new += 1
                    if area.name: area.names[at] = area.name
                area.cells[at] = view.cells[r][c]
        area.walked.add(self.pos)
        self._track(tracks, view, step)
        return new

    def _track(self, tracks, view, step):
        area, seen = self._here(), set()
        for ident, (c, r) in tracks:
            look = view.cells[r][c]; kind = (self.looks.label(look) or (None,))[0] if self.looks else None
            self.tracked[ident] = [Thing(str(ident), area.id, self._cell(c, r), look, kind, "measured", step), 0]; seen.add(ident)
        for ident, entry in list(self.tracked.items()):
            thing = entry[0]
            if ident in seen or thing.area != area.id: continue
            c, r = thing.pos[0] - self.pos[0] + PLAYER[0], thing.pos[1] - self.pos[1] + PLAYER[1]
            if 0 <= c < COLS and 0 <= r < ROWS:
                entry[1] += 1
                if entry[1] >= GONE_VIEWS: del self.tracked[ident]

    def identify(self, view, skip=None):
        """(area, player position) of the known area `view` agrees with at one offset, or None. `skip`: an area that cannot be the answer (the one just left across a cut)."""
        best = None
        for area in self.areas.values():
            if area.id == skip: continue
            where = {}
            for at, look in area.cells.items(): where.setdefault(look, []).append(at)
            votes = Counter()
            for r in range(ROWS):
                for c in range(COLS):
                    if (c, r) != PLAYER:
                        for q in where.get(view.cells[r][c], ()): votes[(q[0] - c + PLAYER[0], q[1] - r + PLAYER[1])] += 1
            for p, _ in votes.most_common(5):
                seen = [(view.cells[r][c], area.cells.get((p[0] + c - PLAYER[0], p[1] + r - PLAYER[1]))) for r in range(ROWS) for c in range(COLS) if (c, r) != PLAYER]
                seen = [(a, b) for a, b in seen if b is not None]
                agree = sum(a == b for a, b in seen)
                if len(seen) >= MIN_OVERLAP and agree >= AGREE * len(seen) and (best is None or agree > best[0]): best = (agree, area.id, p)
        return (best[1], best[2]) if best else None

    # ---- movement ----
    def moved(self, direction, outcome, view, step):
        """One press (any key). Position is the view's: the odometer's summed moves since the last cut plus this area's origin, so a one-cell step,
        a ledge jump and a scripted walk all land right. 'blocked' records the bumped edge, a cut (the outcome, or a blank screen crossed) records an exit
        and identifies or mints the arrival area, 'event' changes nothing else."""
        if self.area is None: self.see(view, step)
        before = self.pos
        if direction in DELTA: self.facing = direction
        if outcome == "cut" or view.area_cut: self._cut(direction, view, step)
        else:
            self.pos = (view.pos[0] + self.origin[0], view.pos[1] + self.origin[1])
            if outcome == "blocked": self._here().blocked.add((*before, direction))
        self.see(view, step)

    def _start(self, area, pos, view):
        self.area, self.pos = area, pos
        self.origin = (pos[0] - view.pos[0], pos[1] - view.pos[1])

    def _cut(self, direction, view, step):
        old, where = self.area, self.pos
        found = self.identify(view, skip=old)  # a cut never lands in the area it left: stairs and doors lead elsewhere, and rooms share floor looks
        self._start(*(found if found else (self._mint(), tuple(view.pos))), view)
        self.arrived = bool(found)
        for e in self.exit_list:
            if (e.area, e.pos, e.dir) == (old, where, direction): e.n += 1; e.to_area, e.to_pos = self.area, self.pos; return
        self.exit_list.append(Exit(old, where, direction, self.area, self.pos, step))

    def lost(self, view, step):
        """Continuity broke (a restored checkpoint after a diverged window): start a new area; nothing is joined and no exit is recorded."""
        self._start(self._mint(), tuple(view.pos), view); self.see(view, step)

    # ---- names ----
    def name_here(self, text, step):
        """Game text read at this position names the area from now on, but only when the player faces a cell the look table labels `sign`: the first line in capitals of 3-18 characters."""
        if self.area is None: return
        area = self._here(); ahead = area.cells.get((self.pos[0] + DELTA[self.facing][0], self.pos[1] + DELTA[self.facing][1]))
        if not (ahead and self.looks and (self.looks.label(ahead) or (None,))[0] == "sign"): return
        for line in (text or "").splitlines():
            line = line.strip()
            if NAME.fullmatch(line) and re.search("[A-Z]", line): area.name = line; return

    def region(self, area=None, pos=None):
        return self.areas[area or self.area].names.get(tuple(pos or self.pos))

    # ---- queries ----
    def exits(self, area=None): return [e for e in self.exit_list if area in (None, e.area)]

    def things(self, area=None):
        area = area or self.area
        out = [t for t, _ in self.tracked.values() if t.area == area]
        if self.looks and area in self.areas:
            for at, look in self.areas[area].cells.items():
                label = self.looks.label(look)
                if label and label[0] in LABELLED: out.append(Thing(f"{area}@{at[0]},{at[1]}", area, at, look, label[0], label[1], self.step))
        return out

    def passable(self, area, at, direction):
        a = self.areas[area]
        if at in a.walked: return True
        expect = self.looks.expect(a.cells[at], direction) if self.looks and at in a.cells else None
        return bool(expect) and expect[0] == "moved"

    def frontier(self, area=None):
        """Walked-or-passable cells with a neighbour never seen, nearest to the player first."""
        area = area or self.area; a = self.areas[area]
        out = [at for at in a.cells if any(self.passable(area, at, d) for d in DELTA) and any((at[0] + dx, at[1] + dy) not in a.cells for dx, dy in DELTA.values())]
        return sorted(out, key=lambda at: (abs(at[0] - self.pos[0]) + abs(at[1] - self.pos[1]), at))

    def route(self, goal, *, area=None, avoid=()):
        """Directions from self.pos to goal over passable cells (unknown cells only as the last step), or None."""
        area = area or self.area; a = self.areas[area]; goal = tuple(goal)
        prev, queue = {self.pos: None}, deque([self.pos])
        while queue and goal not in prev:
            cell = queue.popleft()
            for d, (dx, dy) in DELTA.items():
                n = (cell[0] + dx, cell[1] + dy)
                if n in prev or n in avoid or (*cell, d) in a.blocked: continue
                if n == goal or self.passable(area, n, d):  # the look of the cell being entered decides (S2 records outcomes per target look)
                    prev[n] = (cell, d); queue.append(n)
        if goal not in prev: return None
        path, cur = [], goal
        while prev[cur]:
            cur, d = prev[cur]; path.append(d)
        return path[::-1]

    def save(self):
        """Overwrite memory/map.json (the whole map) and the viewer's tiles.jsonl and places.jsonl (rows keyed by id, as agent.memory.Memory reads them)."""
        self.folder.mkdir(parents=True, exist_ok=True)
        areas = [{"id": a.id, "name": a.name, "cells": [[x, y, look] for (x, y), look in a.cells.items()], "walked": [list(at) for at in sorted(a.walked)],
                  "blocked": [list(edge) for edge in sorted(a.blocked)], "names": [[x, y, name] for (x, y), name in a.names.items()]} for a in self.areas.values()]
        doc = {"areas": areas, "exits": [asdict(e) for e in self.exit_list], "things": [asdict(t) for a in self.areas for t in self.things(a)],
               "current": {"area": self.area, "pos": list(self.pos)}}
        (self.folder / "map.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tiles, places = [], []
        for a in self.areas.values():
            for at in a.cells:
                tiles.append({"id": f"{a.id}@{at[0]},{at[1]}", "place": a.id, "x": at[0], "y": at[1], "floor": any(self.passable(a.id, at, d) for d in DELTA),
                              "blocked": [d for x, y, d in a.blocked if (x, y) == at]})
            regions = Counter(a.names.values()).most_common(1)
            edges = [{"to": e.to_area, "via": e.dir, "ok": e.n} for e in self.exit_list if e.area == a.id]
            places.append({"id": a.id, "name": regions[0][0] if regions else a.id, "state": "live", "edges": edges})
        (self.folder / "tiles.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in tiles), encoding="utf-8")
        (self.folder / "places.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in places), encoding="utf-8")


# ---- scoring against RAM (python -m player.map score [--corpus | RUN ...]) ----
JOINED = (0, 12, 1)  # RAM maps that join without a screen cut (D2); a run adds any other map it entered with no blank screen
DIRS = tuple(DELTA)


def _norm(text): return re.sub(r"[^a-z0-9]", "", text.lower())


def _ratio(a, b): return round(a / b, 4) if b else None


def perceived(run):
    """{step: text} of the recorded perceiver's readings of dialogue screens (the stand-in for Letters.read until S3 is merged)."""
    from player import corpus
    out = {}
    for row in corpus._rows(corpus.RUNS / run / "calls.jsonl"):
        match = re.search(r"\{.*\}", row.get("response") or "", re.S) if row.get("role") == "perceiver" else None
        try: data = json.loads(match.group()) if match else {}
        except json.JSONDecodeError: continue
        if data.get("screen") == "dialogue" and data.get("text"): out[row["step"]] = data["text"]
    return out


def purity(recs, outdoor):
    """Steps off the outdoor maps: the share whose area's majority RAM map is the step's map, and the RAM maps split over several areas."""
    inside = [r for r in recs if r["map"] not in outdoor]
    by, maps = {}, {}
    for r in inside: by.setdefault(r["area"], Counter())[r["map"]] += 1; maps.setdefault(r["map"], set()).add(r["area"])
    major = {a: c.most_common(1)[0][0] for a, c in by.items()}
    return {"n": len(inside), "purity": _ratio(sum(major[r["area"]] == r["map"] for r in inside), len(inside)),
            "split_maps": {m: len(a) for m, a in maps.items() if len(a) > 1}}


def name_attachment(recs, outdoor, names):
    """On outdoor steps after the area has a game-text name: how often the cell's region is the RAM map's own name. `names`: RAM map -> name."""
    named = [r for r in recs if r["map"] in outdoor and r["named"]]
    got = [r for r in named if r["region"]]
    wrong = [r for r in got if _norm(r["region"]) != _norm(names.get(r["map"], ""))]
    first = next((i for i, r in enumerate(recs) if r["named"]), None)
    after = recs[first:] if first is not None else []
    return {"n": len(got), "right": len(got) - len(wrong), "attachment": _ratio(len(got) - len(wrong), len(got)),
            "coverage": _ratio(sum(bool(r["region"]) for r in after), len(after)), "coverage_outdoor": _ratio(len(got), len(named)),
            "wrong": dict(Counter(f"{r['region']} on map {r['map']}" for r in wrong))}


def drift(recs):
    """Offset between Map.pos and RAM (x, y) per (area, RAM map); a change of offset inside one pair is a drift event."""
    base, events = {}, []
    for r in recs:
        off = (r["xy"][0] - r["pos"][0], r["xy"][1] - r["pos"][1]); key = (r["area"], r["map"])
        if base.setdefault(key, off) != off: events.append({"step": r["step"], "area": r["area"], "map": r["map"], "was": base[key], "now": off}); base[key] = off
    return {"events": len(events), "first": events[:5]}


def outdoor_purity(recs, outdoor, key):
    """Information only: all outdoor steps, the share whose group (`key(rec)`) has the step's RAM map as its majority."""
    rows = [r for r in recs if r["map"] in outdoor]; by = {}
    for r in rows: by.setdefault(key(r), Counter())[r["map"]] += 1
    return _ratio(sum(by[key(r)].most_common(1)[0][0] == r["map"] for r in rows), len(rows))


def observe(run):
    """Replay `run` and keep, per press, only what scoring needs (no frames): the view Senses gives, the outcome it measures, and the RAM facts to score against. Returns (rows, warps)."""
    from agent.env_pyboy import PyBoyEnv
    from player import corpus
    from player.senses import Senses, outcome
    warps, rows, senses, seq, dup = {}, [], None, 0, 0

    class Env(PyBoyEnv):
        def close(self):
            try: warps.setdefault(corpus.read(self)["map"], corpus.world(self)["warps"])
            except Exception: pass  # a state mid-battle or mid-scroll: that map's warps stay unknown
            super().close()

    for press in corpus.presses(run, make_env=Env):
        first = None
        if senses is None or press.resync:
            senses = Senses(); senses.listen(press.before, 0); seq = 0
            first = senses.view(press.before); dup = len(press.idle)  # before is already after the idle ticks
        # the idle ticks run before a press first replay the previous press's settle (which its frames already hold), then add the frames the game ran on its own
        for seq, frame in enumerate(press.idle[dup:] + press.frames, seq + 1): senses.listen(frame, seq)
        dup = len(press.frames) - press.held
        view = senses.view(press.after)
        keep = lambda v: v and {"cells": v.cells, "layout": v.layout, "pos": list(v.pos), "area_cut": v.area_cut}
        rows.append({"step": press.step, "key": press.key, "got": outcome(press.before, press.after, press.key, press.blank_seen) if press.key in DELTA else None, "blank": press.blank_seen,
                     "window": press.window, "resync": press.resync, "first": keep(first), "view": keep(view),
                     "a": {k: press.ram_before[k] for k in ("map", "x", "y")}, "b": {k: press.ram_after[k] for k in ("map", "x", "y", "map_h")}})
    return rows, warps


def _scored(run):
    """`observe` is the slow part (re-emulation): its rows are kept in .tmp/v2/s4/obs/<run>.json.gz (a few MB, no frames); delete the file to replay again."""
    import gzip
    path = Path(".tmp/v2/s4/obs") / (run + ".json.gz")
    if path.exists(): rows, warps = json.loads(gzip.decompress(path.read_bytes()))
    else:
        rows, warps = observe(run); path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(json.dumps([rows, warps]).encode()))
    return score_run(run, (rows, {int(k): v for k, v in warps.items()}))


def score_run(run, observed=None):
    import tempfile
    from player import corpus
    from player.looks import LookTable
    from player.senses import View
    rows, warps = observed or observe(run)
    mk = lambda v: View(v["cells"], [], v["layout"], tuple(v["pos"]), v["area_cut"])
    texts, recs, joined, seen_maps, count = perceived(run), [], set(), set(), Counter()
    exits, crossed, crossed_exit, names_read = Counter(), set(), set(), 0
    with tempfile.TemporaryDirectory() as tmp:
        looks = LookTable(corpus.RUNS / "looks" / "pokemon_red.v2.jsonl", "v2_s4_" + run)
        mp = Map(tmp, looks)
        for row in rows:
            count[row["window"]] += 1; count["presses"] += 1; count["resync"] += row["resync"]
            step, key, got, a, b = row["step"], row["key"], row["got"], row["a"], row["b"]
            if row["first"]: mp.lost(mk(row["first"]), step) if mp.area else mp.see(mk(row["first"]), step)
            view = mk(row["view"])
            mp.moved(key, got or "event", view, step)
            had = mp.areas[mp.area].name
            if texts.get(step + 1): mp.name_here(texts[step + 1], step)
            names_read += mp.areas[mp.area].name != had
            if a["map"] != b["map"] and not row["blank"]: joined |= {a["map"], b["map"]}
            if key in DIRS and a["map"] != b["map"] and row["blank"]:  # a real crossing: which RAM warp, did Map record an exit, was the arrival identified
                dx, dy = DELTA[key]; hit = [w for w in warps.get(a["map"], ()) if (w["x"], w["y"]) in ((a["x"], a["y"]), (a["x"] + dx, a["y"] + dy))]
                crossed.add((a["map"], a["x"], a["y"], key)); exits["crossings"] += 1; exits["warp_known"] += a["map"] in warps
                if got == "cut":
                    crossed_exit.add((a["map"], a["x"], a["y"], key)); exits["recorded"] += 1; exits["on_warp"] += bool(hit)
                    if b["map"] in seen_maps:
                        exits["return_trips"] += 1; exits["identified"] += mp.arrived
                        exits["identified_right"] += mp.arrived and Counter(r["map"] for r in recs if r["area"] == mp.area).most_common(1)[0][0] == b["map"]
            seen_maps.add(b["map"])
            if not b["map_h"]: continue  # no map loaded yet (title screen, intro): nothing to score
            recs.append({"step": step, "area": mp.area, "pos": mp.pos, "map": b["map"], "xy": (b["x"], b["y"]), "region": mp.region(), "named": bool(mp.areas[mp.area].name)})
    outdoor = set(JOINED) | joined
    result = {"presses": {k: count[k] for k in ("presses", "faithful", "diverged", "resync")}, "scored_steps": len(recs), "outdoor_maps": sorted(outdoor),
              "names_read": names_read, "purity": purity(recs, outdoor), "names": name_attachment(recs, outdoor, corpus.MAP_NAMES), "drift": drift(recs),
              "outdoor_all_steps_purity": {"by_area": outdoor_purity(recs, outdoor, lambda r: r["area"]), "by_area_region": outdoor_purity(recs, outdoor, lambda r: (r["area"], r["region"]))},
              "exits": {**{k: exits[k] for k in ("crossings", "recorded", "on_warp", "warp_known", "return_trips", "identified", "identified_right")},
                        "precision": _ratio(exits["on_warp"], exits["recorded"]), "recall": _ratio(len(crossed_exit), len(crossed))}}
    try: result["m1_purity"] = json.loads(Path(".tmp/audit", run + ".json").read_text(encoding="utf-8"))["M1"]["purity"]
    except (OSError, KeyError, ValueError): result["m1_purity"] = None
    return run, result


def passes(result):
    p, n = result["purity"]["purity"], result["names"]["attachment"]
    return {"purity": p is None or p >= .95, "names": n is None or not result["names_read"] or n >= .95, "drift": result["drift"]["events"] == 0}


def main(argv):
    from concurrent.futures import ProcessPoolExecutor
    from player import corpus
    if argv[:1] != ["score"]: sys.exit("usage: python -m player.map score [--corpus | RUN ...]")
    runs = list(corpus.CORPUS) if "--corpus" in argv else [a for a in argv[1:] if not a.startswith("-")]
    with ProcessPoolExecutor() as pool: done = dict(pool.map(_scored, runs))
    for r in done.values(): r["pass"] = passes(r)
    out = Path(".tmp/v2/s4"); out.mkdir(parents=True, exist_ok=True)
    summary = {"pass": all(all(r["pass"].values()) for r in done.values()), "runs": done}
    (out / "map.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(json.dumps({"pass": summary["pass"], **{run: r["pass"] for run, r in done.items()}}, indent=1))


if __name__ == "__main__": main(sys.argv[1:])
