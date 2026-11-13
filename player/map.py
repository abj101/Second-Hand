"""Where things are: one coordinate frame per connected area, exits only at measured scene cuts, names only from game text.

`Map` takes no model and never reads RAM. Scoring (`python -m player.map score`) is the only code here that does, through `player.corpus`.
"""
import heapq
import json
import re
import sys
from collections import Counter, deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

from bench.executor import DELTA
from player.senses import COLS, PLAYER, ROWS

MIN_OVERLAP, AGREE = 20, 0.8  # a view matches a known area when >= 20 of its cells are stored there and >= 80% of those agree at one offset
STOOD = 3  # a cell stood on fewer times than this does not outvote a look table that strongly says wall
GONE_VIEWS = 24  # a tracked thing missing from its on-screen cell this many views in a row is dropped
LABELLED = ("sign", "door", "stairs", "person", "object")
NAME = re.compile(r"[A-Z0-9 .'!?\-é�]{3,18}")  # capitals (the game's own 'POKéMON' included); needs a letter, checked below


@dataclass
class Edge:
    """One press direction from one cell of an area, with what its presses did. An exit is an edge that cut (`to_area` says where)."""
    area: str; pos: tuple; dir: str; step: int = 0; source: str = "measured"
    tally: Counter = field(default_factory=Counter)  # outcome -> presses: moved | blocked | cut
    to_area: str | None = None; to_pos: tuple | None = None
    asked: Counter = field(default_factory=Counter)  # the interact button pressed after a bump: text | none
    said: str = ""  # the last text that button showed
    failed: int = 0  # trips that pressed this exit expecting a cut and got none
    opens: list = field(default_factory=list)  # the rows of the menu this edge's A press opened (empty: none did)
    again: int = 0; read_at: int = 0  # texts read again identical to the one before; the decision of the last read

    @property
    def n(self): return self.tally["cut"]  # crossings that cut

    @property
    def tries(self): return sum(self.tally.values())  # (the interact presses are in `asked`)  # presses of this edge, cut or not


@dataclass
class Thing:
    id: str; area: str; pos: tuple; look: str; kind: str | None; source: str; seen: int


class _Area:
    def __init__(self, ident):
        self.id, self.name = ident, None  # name: what game text last called this area; applies to cells first seen from now on
        self.cells, self.names = {}, {}  # (x, y) -> look; (x, y) -> region name
        self.walked = set()  # cells stood on
        self.stood = Counter()  # cell -> times stood on (one drifted position is one count)
        self.votes = {}  # (x, y) -> Counter of looks seen there: the cell's look is the commonest, so a walking sprite never becomes a tile
        self.caption = None  # the teacher's guess at what the area looks like ('' once asked and unanswered)
        self.atlas = False  # loaded from the atlas (its id is a member key, never an 'aN')
        self.cands = {}  # a fresh area standing where several atlas areas matched: atlas area -> offset (atlas cell = this area's cell + offset), until an exit or a name settles which


class Map:
    def __init__(self, folder, looks=None):
        """`folder`: the run's memory/ folder. `looks`: an optional player.looks.LookTable (labels and `expect` for passability and things)."""
        self.folder, self.looks = Path(folder), looks
        self.areas, self.edges, self.tracked, self.origin = {}, {}, {}, (0, 0)  # edges: (area, cell, dir) -> Edge, for every edge pressed
        self.area, self.pos, self.facing, self.view, self.step, self.arrived = None, (0, 0), "DOWN", None, 0, False
        self.left = {}  # area -> the step the player last cut out of it
        self.boxed = None  # the edge whose cut led into a box (not yet an exit); area and position are held while it is on screen
        self.pending = False  # atlas mode: the first open-layout view still has to place the player
        self.resume = False  # restore mode: the first view still has to set the origin
        self.ambiguous = []  # [(area, player position)] of the atlas areas the last `identify` could not choose between
        self.came = None  # the edge the last cut crossed

    # ---- areas and cells ----
    def _mint(self):
        ident = f"a{len(self.areas) + 1}"; self.areas[ident] = _Area(ident)
        return ident

    def _here(self): return self.areas[self.area]

    def _cell(self, c, r): return (self.pos[0] + c - PLAYER[0], self.pos[1] + r - PLAYER[1])

    def see(self, view, step, tracks=()):
        """Store each visible cell's look. `tracks`: (id, (col, row)) of tracker tracks on screen; those cells and the player's are sprites, not tiles."""
        self._resumed(view)
        if self.area is None:
            if self.pending and view.layout != "open": self.view, self.step = view, step; return 0  # a box covers the tiles: wait for the first open view
            found = self.identify(view) if self.pending else None
            if self.pending and not found: self.pending = False; self.lost(view, step); return 0  # nothing known here: a fresh area (lost sees the view)
            self.pending = False
            self._start(*found, view) if found else self._start(self._mint(), tuple(view.pos), view)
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
                v = area.votes.setdefault(at, Counter()); v[view.cells[r][c]] += 1
                area.cells[at] = view.cells[r][c] if at not in area.cells or v[view.cells[r][c]] >= v[area.cells[at]] else area.cells[at]
        area.walked.add(self.pos); area.stood[self.pos] += 1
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

    def _agree(self, area, p, view):
        """(cells that agree, cells compared) of `view` placed with the player at `p` in `area`."""
        seen = [(view.cells[r][c], area.cells.get((p[0] + c - PLAYER[0], p[1] + r - PLAYER[1]))) for r in range(ROWS) for c in range(COLS) if (c, r) != PLAYER]
        seen = [(a, b) for a, b in seen if b is not None]
        return sum(a == b for a, b in seen), len(seen)

    def _fits(self, area, view):
        """[(cells that agree, cells compared, player position)] of the five offsets where most of `view`'s looks sit in `area`."""
        where = {}
        for at, look in area.cells.items(): where.setdefault(look, []).append(at)
        votes = Counter()
        for r in range(ROWS):
            for c in range(COLS):
                if (c, r) != PLAYER:
                    for q in where.get(view.cells[r][c], ()): votes[(q[0] - c + PLAYER[0], q[1] - r + PLAYER[1])] += 1
        return [(*self._agree(area, p, view), p) for p, _ in votes.most_common(5)]

    def rank(self, view):
        """[(area, player position, share of compared cells that agree)] best first, for every area sharing at least MIN_OVERLAP cells with `view` at its best offset."""
        out = []
        for area in self.areas.values():
            fits = [(a / n, a, p) for a, n, p in self._fits(area, view) if n >= MIN_OVERLAP]
            if fits: share, _, p = max(fits); out.append((area.id, p, share))
        return sorted(out, key=lambda x: -x[2])

    def identify(self, view, skip=None):
        """(area, player position) of the known area `view` agrees with at one offset, or None. `skip`: an area that cannot be the answer (the one just left across a cut).
        Two or more atlas areas matching (identical interiors) choose nothing: they are left in `self.ambiguous` and only areas of this run can be the answer."""
        fits = []
        for area in self.areas.values():
            if area.id == skip: continue
            best = None
            for agree, n, p in self._fits(area, view):
                if n >= MIN_OVERLAP and agree >= AGREE * n and (best is None or agree > best[0]): best = (agree, area.id, p)
            if best: fits.append(best)
        atlas = [f for f in fits if self.areas[f[1]].atlas]
        self.ambiguous = [(f[1], f[2]) for f in atlas] if len(atlas) >= 2 else []
        if self.ambiguous: fits = [f for f in fits if not self.areas[f[1]].atlas]
        best = max(fits, key=lambda f: f[0], default=None)
        return (best[1], best[2]) if best else None

    def _fresh(self, view):
        """Mint an area for a view that matched nothing (or several atlas areas: they become its candidates) and stand in it."""
        ident = self._mint(); self.areas[ident].cands = {a: (p[0] - view.pos[0], p[1] - view.pos[1]) for a, p in self.ambiguous}; self.ambiguous = []
        self._start(ident, tuple(view.pos), view)

    def _resumed(self, view):
        if self.resume: self.resume = False; self.origin = (self.pos[0] - view.pos[0], self.pos[1] - view.pos[1])  # restored: the exact position is kept, the first view only sets the origin

    # ---- movement ----
    def edge(self, area, at, d): return self.edges.setdefault((area, tuple(at), d), Edge(area, tuple(at), d, self.step))

    def shut(self, area, at, d):
        """Most presses of this edge bumped (a stray move or bump does not outvote the rest)."""
        e = self.edges.get((area, tuple(at), d))
        return bool(e) and e.tally["blocked"] > e.tally["moved"] + e.tally["cut"]

    def under(self):
        """The look of the cell the player stands on, if it was seen from elsewhere (the player's own sprite covers it on screen)."""
        return self._here().cells.get(tuple(self.pos)) if self.area else None

    def moved(self, direction, outcome, view, step):
        """One press (any key). Position is the view's: the odometer's summed moves since the last cut plus this area's origin, so a one-cell step,
        a ledge jump and a scripted walk all land right. A move, a bump or a cut tallies the edge pressed (cell, direction); a cut also identifies or
        mints the arrival area and makes the edge an exit. 'event' changes nothing else."""
        self._resumed(view)
        if self.area is None: self.see(view, step)
        if self.area is None: return
        before = self.pos
        if direction in DELTA: self.facing = direction
        cut = outcome == "cut" or view.area_cut
        what = "cut" if cut else outcome
        edge = self.edge(self.area, before, direction) if what in ("moved", "blocked", "cut") and (direction in DELTA or cut) else None
        if cut and view.layout != "open":  # a cut into a box (battle, menu) is a screen change, not an area change: hold area and position, the edge waits
            self.boxed = self.boxed or edge
        elif cut and self.boxed:  # the box closed: the same area if its stored cells agree with what is on screen, else the cut was an exit after all
            edge, self.boxed = self.boxed, None
            found = self.identify(view)
            if found and found[0] == self.area: self._start(*found, view)
            else: edge.tally["cut"] += 1; self._cut(edge, view, step)
        else:
            self.boxed = None
            if edge: edge.tally[what] += 1
            if cut: self._cut(edge, view, step)
            else: self.pos = (view.pos[0] + self.origin[0], view.pos[1] + self.origin[1])
        self.see(view, step)

    def _start(self, area, pos, view):
        self.area, self.pos = area, pos
        self.origin = (pos[0] - view.pos[0], pos[1] - view.pos[1])

    def _cut(self, edge, view, step):
        self.left[edge.area] = step; self.came = edge
        found = self._stored(edge, view) or self.identify(view, skip=edge.area)  # a cut never lands in the area it left: stairs and doors lead elsewhere, and rooms share floor looks
        if found: self._start(*found, view)
        else: self._fresh(view)
        self.arrived = bool(found)
        edge.to_area, edge.to_pos = self.area, self.pos
        fresh = self.areas.get(edge.area)
        if fresh and fresh.cands and found:  # standing in a fresh area that several atlas areas matched: the one with an atlas exit here to where this cut went is it
            hit = [x for x, off in fresh.cands.items() if (e := self.edges.get((x, (edge.pos[0] + off[0], edge.pos[1] + off[1]), edge.dir))) and e.to_area == self.area]
            if len(hit) == 1: self._join(fresh.id, hit[0], fresh.cands[hit[0]])

    def _stored(self, edge, view):
        """A known exit goes where it went: its stored destination, when the view agrees with it there."""
        if edge.to_area in self.areas and edge.to_area != edge.area and edge.to_pos:
            agree, n = self._agree(self.areas[edge.to_area], edge.to_pos, view)
            if n >= MIN_OVERLAP and agree >= AGREE * n: return edge.to_area, tuple(edge.to_pos)

    def _join(self, fresh, target, off):
        """Fold area `fresh` into `target`: its cell (x, y) becomes (x + off[0], y + off[1]); edges, tallies, things and the player's position follow."""
        f, t = self.areas.pop(fresh), self.areas[target]
        mv = lambda at: (at[0] + off[0], at[1] + off[1])
        for at, look in f.cells.items(): t.cells.setdefault(mv(at), look)
        for at, v in f.votes.items(): t.votes.setdefault(mv(at), Counter()).update(v)
        t.walked |= {mv(at) for at in f.walked}; t.stood.update({mv(at): n for at, n in f.stood.items()})
        for at, name in f.names.items(): t.names.setdefault(mv(at), name)
        t.name = t.name or f.name
        for key, e in list(self.edges.items()):
            if e.to_area == fresh: e.to_area, e.to_pos = target, mv(e.to_pos)
            if e.area != fresh: continue
            del self.edges[key]; e.area, e.pos = target, mv(e.pos)
            old = self.edges.setdefault((target, e.pos, e.dir), e)
            if old is not e: old.tally += e.tally; old.asked += e.asked; old.failed += e.failed; old.said = old.said or e.said; old.opens = old.opens or e.opens; old.again += e.again; old.read_at = max(old.read_at, e.read_at); old.to_area, old.to_pos = old.to_area or e.to_area, old.to_pos or e.to_pos
        if fresh in self.left: self.left[target] = max(self.left.pop(fresh), self.left.get(target, 0))
        for entry in self.tracked.values():
            if entry[0].area == fresh: entry[0].area, entry[0].pos = target, mv(entry[0].pos)
        if self.area == fresh: self.area, self.pos, self.origin = target, mv(self.pos), (self.origin[0] + off[0], self.origin[1] + off[1])

    def lost(self, view, step):
        """Continuity broke (a restored checkpoint after a diverged window): start a new area; nothing is joined and no exit is recorded."""
        self.boxed = None; self._fresh(view); self.see(view, step)

    # ---- names ----
    def name_here(self, text, step):
        """Game text read at this position names the area from now on, but only when the player faces a cell the look table labels `sign`: the first line in capitals of 3-18 characters."""
        if self.area is None: return
        area = self._here(); ahead = area.cells.get((self.pos[0] + DELTA[self.facing][0], self.pos[1] + DELTA[self.facing][1]))
        if not (ahead and self.looks and (self.looks.label(ahead) or (None,))[0] == "sign"): return
        for line in (text or "").splitlines():
            line = line.strip()
            if NAME.fullmatch(line) and re.search("[A-Z]", line):
                area.name = line
                hit = [x for x in area.cands if line == self.areas[x].name or line in self.areas[x].names.values()]  # a fresh area standing where several atlas areas matched: the name settles which
                if len(hit) == 1: self._join(area.id, hit[0], area.cands[hit[0]])
                return

    def region(self, area=None, pos=None):
        return self.areas[area or self.area].names.get(tuple(pos or self.pos))

    # ---- queries ----
    def exits(self, area=None): return [e for e in self.edges.values() if e.to_area and area in (None, e.area)]

    def things(self, area=None):
        area = area or self.area
        out = [t for t, _ in self.tracked.values() if t.area == area]
        if self.looks and area in self.areas:
            for at, look in self.areas[area].cells.items():
                label = self.looks.label(look)
                if label and label[0] in LABELLED: out.append(Thing(f"{area}@{at[0]},{at[1]}", area, at, look, label[0], label[1], self.step))
        return out

    def _look(self, area, at): return self.areas[area].cells.get(tuple(at))

    def passable(self, area, at, direction, frm=None):
        """The player may stand on `at`: it was stood on, or the look table expects a press toward it (from the look stood on, `frm`) to move."""
        a = self.areas[area]; look = self._look(area, at)
        expect = self.looks.expect(look, direction, under=frm and self._look(area, frm)) if self.looks and look else None
        strong = lambda e: bool(e) and e[0] == "blocked" and e[1] >= .9 and e[2] >= 5
        wall = strong(expect) or bool(self.looks and look and any(strong(self.looks.expect(look, k)) for k in DELTA))  # bumped from any side
        if at in a.walked and not (wall and a.stood[at] < STOOD): return True  # a look table that strongly says wall outvotes a cell stood on once or twice
        return bool(expect) and expect[0] == "moved"

    def _search(self, area, goal=None, avoid=(), start=None):
        """Breadth-first over passable cells from `start` (the player) (unknown cells only as `goal`): {cell: (previous cell, direction)} and {cell: steps}."""
        start = tuple(start or self.pos)
        prev, steps, queue = {start: None}, {start: 0}, deque([start])
        while queue and goal not in prev:
            cell = queue.popleft()
            for d, (dx, dy) in DELTA.items():
                n = (cell[0] + dx, cell[1] + dy)
                if n in prev or n in avoid: continue
                if n == goal or (not self.shut(area, cell, d) and self.passable(area, n, d, cell)):  # the goal is what a bump is for
                    prev[n], steps[n] = (cell, d), steps[cell] + 1; queue.append(n)
        return prev, steps

    def settled(self, area, at, d, action):
        """The look table predicts this edge's `action` (a direction, or the interact button) for the pair (look stood on, look ahead), sure enough to skip testing it:
        every press agreed, or 90% of at least 5 did."""
        n = (at[0] + DELTA[d][0], at[1] + DELTA[d][1]); cells = self.areas[area].cells
        e = self.looks.expect(cells[n], action, under=self._look(area, at), pair_only=True) if self.looks and n in cells else None
        return bool(e) and (e[1] == 1 or (e[1] >= .9 and e[2] >= 5)) and (action == "A" or e[0] in ("blocked", "moved", "cut"))  # a pair that cuts is an exit, offered as one: explore does not re-press it

    def untried(self, area=None, start=None):
        """[(steps, cell, direction)] nearest first, edges predicted to cut last: edges of cells the player can reach whose move no press has tried and the look table does not settle, or that
        bumped (or are sure to) and whose interact button was never pressed and is not settled either. `start`: where to count steps from in an area the player is not in."""
        area = area or self.area; out, cuts = [], set()
        for at, steps in self._search(area, start=start)[1].items():
            for d in DELTA:
                e = self.edges.get((area, at, d))
                if e and e.tries: need = self.shut(area, at, d) and not e.asked and not self.settled(area, at, d, "A")
                else:
                    pred = self.looks.expect(self._look(area, (at[0] + DELTA[d][0], at[1] + DELTA[d][1])) or "", d, under=self._look(area, at), pair_only=True) if self.looks else None
                    need = not self.settled(area, at, d, d) or (pred is not None and pred[0] == "blocked" and not self.settled(area, at, d, "A"))
                if need:
                    out.append((steps, at, d))
                    ahead = self._look(area, (at[0] + DELTA[d][0], at[1] + DELTA[d][1]))
                    pred = self.looks.expect(ahead, d, under=self._look(area, at)) if self.looks and ahead and not (e and e.tries) else None
                    if pred and pred[0] == "cut": cuts.add((steps, at, d))  # an edge the tally says cuts is pressed after every other: it leaves the area before the area is covered
        return sorted(out, key=lambda x: (x in cuts, x))

    def bearing(self, at, d):
        """Compass direction from the player to the cell the edge (at, d) tests, by the longer axis."""
        x, y = at[0] + DELTA[d][0] - self.pos[0], at[1] + DELTA[d][1] - self.pos[1]
        if not (x or y): return d
        return ("UP" if y < 0 else "DOWN") if abs(y) >= abs(x) else ("LEFT" if x < 0 else "RIGHT")

    def frontier(self):
        """{compass direction: [(steps, cell, direction)] nearest first} of the untried edges in the player's area, walking only: an edge already bumped waits for explore's A."""
        out = {}
        for u in self.untried():
            e = self.edges.get((self.area, u[1], u[2]))
            if not (e and e.tries): out.setdefault(self.bearing(*u[1:]), []).append(u)
        return out

    def trip(self, goal):
        """(steps, legs) from the player's area to area `goal` over recorded exits: legs are [(area, exit cell, direction)], the cheapest by steps inside each area
        (an exit that failed more often than it cut is not used); ([] legs when already there), None when no recorded exits lead there."""
        if self.area is None: return None
        best, heap, done = {self.area: (0, [], self.pos)}, [(0, self.area)], set()
        while heap:
            cost, area = heapq.heappop(heap)
            if area in done: continue
            done.add(area); _, legs, entry = best[area]
            if area == goal: return cost, legs
            steps = self._search(area, start=entry)[1]
            for e in self.exits(area):
                c = cost + steps.get(e.pos, 0)
                if e.dir in DELTA and e.pos in steps and e.failed <= e.n and (e.to_area not in best or c < best[e.to_area][0]):
                    best[e.to_area] = (c, [*legs, (area, e.pos, e.dir)], e.to_pos); heapq.heappush(heap, (c, e.to_area))
        return None

    def fail(self, area, at, d):
        """A trip pressed this exit and it did not cut."""
        self.edge(area, at, d).failed += 1

    def route(self, goal, *, area=None, avoid=()):
        """Directions from self.pos to goal over passable cells (unknown cells only as the last step), or None."""
        prev = self._search(area or self.area, tuple(goal), avoid)[0]; goal = tuple(goal)
        if goal not in prev: return None
        path, cur = [], goal
        while prev[cur]:
            cur, d = prev[cur]; path.append(d)
        return path[::-1]

    @classmethod
    def load(cls, src, mode="restore", folder=None, looks=None):
        """Read `src`/map.json. restore: the exact saved state, area and position included (the first view only sets the origin; nothing is identified).
        atlas: geometry only (cells, walked, names, captions, exits with source 'atlas'), no player yet: the first open view is placed by `identify`, or starts a fresh area.
        Either way `folder` (default `src`) is where this map saves."""
        doc = json.loads((Path(src) / "map.json").read_text(encoding="utf-8")); m = cls(folder or src, looks)
        for a in doc["areas"]:
            area = m.areas[a["id"]] = _Area(a["id"]); area.name, area.caption = a.get("name"), a.get("caption")
            area.cells, area.walked = {(x, y): look for x, y, look in a["cells"]}, {tuple(w) for w in a["walked"]}
            area.stood = Counter({(x, y): n for x, y, n in a["stood"]}) if "stood" in a else Counter({tuple(w): 1 for w in a["walked"]})  # records before `stood`: every walked cell counts once
            area.names, area.votes = {(x, y): n for x, y, n in a["names"]}, {(x, y): Counter(c) for x, y, c in a["votes"]}
            area.atlas, area.cands = mode == "atlas" or a.get("atlas", False), {k: tuple(v) for k, v in a.get("cands", {}).items()}
        pos = lambda p: tuple(p) if p else None
        if mode == "restore":
            for e in doc["edges"]:
                m.edges[(e["area"], tuple(e["pos"]), e["dir"])] = Edge(e["area"], tuple(e["pos"]), e["dir"], e["step"], e["source"], Counter(e["tally"]), e["to_area"], pos(e["to_pos"]), Counter(e["asked"]), e["said"], e["failed"], e.get("opens", []), e.get("again", 0), e.get("read_at", 0))
            m.left, m.area, m.pos, m.resume = doc["left"], doc["current"]["area"], tuple(doc["current"]["pos"]), True
        else:
            for e in doc["exits"]: m.edges[(e["area"], tuple(e["pos"]), e["dir"])] = Edge(e["area"], tuple(e["pos"]), e["dir"], 0, "atlas", Counter(cut=max(e.get("n", 1), 1)), e["to_area"], pos(e["to_pos"]))
            m.pending = True
        return m

    def save(self):
        """Overwrite memory/map.json (the whole map) and the viewer's tiles.jsonl and places.jsonl (rows keyed by id, as agent.memory.Memory reads them)."""
        self.folder.mkdir(parents=True, exist_ok=True)
        areas = [{"id": a.id, "name": a.name, "cells": [[x, y, look] for (x, y), look in a.cells.items()], "walked": [list(at) for at in sorted(a.walked)], "stood": [[*at, n] for at, n in a.stood.items()],
                  "blocked": [[*e.pos, e.dir] for e in self.edges.values() if e.area == a.id and self.shut(a.id, e.pos, e.dir)], "names": [[x, y, name] for (x, y), name in a.names.items()],
                  "caption": a.caption, "votes": [[x, y, dict(c)] for (x, y), c in a.votes.items()], "atlas": a.atlas, "cands": {k: list(v) for k, v in a.cands.items()}} for a in self.areas.values()]
        doc = {"areas": areas, "exits": [{"area": e.area, "pos": e.pos, "dir": e.dir, "to_area": e.to_area, "to_pos": e.to_pos, "step": e.step, "source": e.source, "n": e.n, "tries": e.tries} for e in self.exits()], "things": [asdict(t) for a in self.areas for t in self.things(a)],
               "edges": [{"area": e.area, "pos": e.pos, "dir": e.dir, "step": e.step, "source": e.source, "tally": dict(e.tally), "to_area": e.to_area, "to_pos": e.to_pos,
                          "asked": dict(e.asked), "said": e.said, "failed": e.failed, "opens": e.opens, "again": e.again, "read_at": e.read_at} for e in self.edges.values()],
               "left": self.left, "current": {"area": self.area, "pos": list(self.pos)}}
        (self.folder / "map.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tiles, places = [], []
        for a in self.areas.values():
            for at in a.cells:
                tiles.append({"id": f"{a.id}@{at[0]},{at[1]}", "place": a.id, "x": at[0], "y": at[1], "floor": any(self.passable(a.id, at, d) for d in DELTA),
                              "blocked": [d for d in DELTA if self.shut(a.id, at, d)]})
            regions = Counter(a.names.values()).most_common(1)
            edges = [{"to": e.to_area, "via": e.dir, "ok": e.n} for e in self.exits(a.id)]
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
