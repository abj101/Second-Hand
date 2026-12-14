"""Where things are: one coordinate frame per connected area, exits only at measured scene cuts, names only from game text.

`Map` takes no model and never reads RAM. Scoring (`python -m player.map score`) is the only code here that does, through `player.corpus`.
"""
import heapq
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path


from PIL import Image

from bench.executor import DELTA, OPPOSITE
from player.senses import COLS, PLAYER, ROWS
from player.signs import _key, split
from player.things import KINDS, Things

LINK = 4  # steps between a room's exit and where its door led in, still one door (Map._linked)
MIN_OVERLAP, AGREE = 20, 0.8  # a view matches a known area when >= 20 of its cells are stored there and >= 80% of those agree at one offset
COST = 4  # extra steps a route is charged for a cell nothing has tested, scaled by (1 - the chance)
HELD = .7  # the same, where the player stood when a box opened over the place
STOOD = 3  # a cell stood on fewer times than this does not outvote a look table that strongly says wall
OUT_CUTS = 2  # a look whose presses in one direction cut this often, over every run, may be a way out that way: an edge toward it nobody pressed here is untested, not a wall
STAND = .8  # share of a cell's >= 3 votes its stable look needs: a cell showing another look is standing there (a sprite, or the head of one)
HEAD = (PLAYER[0], PLAYER[1] - 1)  # the cell above the player: the top of the player's own sprite, drawn 4 px over it
PULL = 2  # steps explore walks further for each cell an untried edge lies toward the side it was asked for
GONE_VIEWS = 24  # a tracked thing missing from its on-screen cell this many views in a row is dropped
LABELLED = ("sign", "door", "stairs", "person", "object")
WALK = ("floor", "grass", "door", "stairs")  # the kinds a player can stand on or walk through
NAMED = {"person": "p", "object": "o", "sign": "s", "door": "d", "stairs": "t"}  # a kind the teacher named, as its lowercase letter on the ascii map


SIDE = {"UP": "north", "RIGHT": "east", "DOWN": "south", "LEFT": "west"}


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
    back: str = ""; frozen: int = -1  # the text a press of this edge showed before the player was turned back, and the Map.epoch it was turned back in
    none_at: int = 0  # the decision of the last A press that showed nothing, 0 once a later one showed text

    @property
    def n(self): return self.tally["cut"]  # crossings that cut

    @property
    def tries(self): return sum(self.tally.values())  # (the interact presses are in `asked`)  # presses of this edge, cut or not


@dataclass
class Thing:
    id: str; area: str; pos: tuple; look: str; kind: str | None; source: str; seen: int


class _Area:
    def __init__(self, ident):
        self.id, self.name = ident, None  # name: what the first sign read in this area calls the ground it stands on
        self.cells, self.names, self.split_at = {}, {}, None  # (x, y) -> look; (x, y) -> the name of its part, once signs with two names were read; the cells and signs that was worked out from
        self.walked = set()  # cells stood on
        self.carried = 0  # cells the game moved the player here (an escort, a scripted walk), seen by the scroll tracker
        self.stood = Counter()  # cell -> times stood on (one drifted position is one count)
        self.votes = {}  # (x, y) -> Counter of looks seen there: the cell's look is the commonest, so a walking sprite never becomes a tile
        self.caption = None  # the teacher's guess at what the area looks like ('' once asked and unanswered)
        self.kind = None  # the teacher's guess: indoors/outdoors/other
        self.kind_seen = None  # the eyes' last answer: `kind` is set only when two looks agree
        self.label = None  # a name for the place that is not the game's own (none is set since the planner was dropped; kept so old map.json files load)
        self.looked_cells = 0  # the cell count at the teacher's last look at the place (0: never looked)
        self.atlas = False  # loaded from the atlas (its id is a member key, never an 'aN')
        self.cands = {}  # a fresh area standing where several atlas areas matched: atlas area -> offset (atlas cell = this area's cell + offset), until an exit or a name settles which
        self.tiles = {}  # (x, y) -> the cell's 16 px picture as last seen (in memory only): `Map.canvas` draws the place from these


class Map:
    def __setstate__(self, d): self.__dict__.update(d, _seen=-1)  # a checkpoint resume (player.run) recomputes beliefs: the code may have changed since they were cached

    def __init__(self, folder, looks=None, eyes=None):
        """`folder`: the run's memory/ folder. `looks`: an optional player.looks.LookTable (labels and `expect` for passability and things). `eyes`: the run's player.eyes.Eyes, whose
        chance ranks and costs cells nothing has tested (it never walls one)."""
        self.folder, self.looks, self.eyes, self.frame = Path(folder), looks, eyes, None
        self.areas, self.edges, self.tracked, self.origin = {}, {}, {}, (0, 0)  # edges: (area, cell, dir) -> Edge, for every edge pressed
        self.area, self.pos, self.facing, self.view, self.step, self.arrived = None, (0, 0), "DOWN", None, 0, False
        self.left = {}  # area -> the step the player last cut out of it
        self.boxed = None  # the edge whose cut led into a box (not yet an exit); area and position are held while it is on screen
        self.held_box = False  # the held cut itself landed on a box (a scripted walk under text), not on a picture: the first open view settles it
        self.pending = False  # atlas mode: the first open-layout view still has to place the player
        self.resume = False  # restore mode: the first view still has to set the origin
        self.ambiguous = []  # [(area, player position)] of the atlas areas the last `identify` could not choose between
        self.came = None  # the edge the last cut crossed
        self._belief, self._kind, self._seen = {}, {}, -1  # look -> passability belief / kind belief, valid while the look table's version is _seen
        self.epoch = 0  # bumped when the world may have changed (a lead closed, a readout changed): turned-back edges are then testable again
        self.shown = None  # what the last `ascii` showed: its origin, glyphs and lettered exits, for reading an action's coordinates back
        self.masked = set()  # screen cells of the last open view that are sprites or sprite heads (and the player's): never voted, the callers skip them
        self.sprites_seen = 0  # track ids minted so far: t1, t2, ...
        self.heading = {}  # track id -> the direction it last moved one cell in (measured; a moving sprite faces the way it walks, 30 of 33 times against RAM)
        self.track_kind = {}  # track id -> [kind, source]: a track's own label (a guess until it moves on its own, A facing it shows text, or the player walks onto it)
        self.anchor = {}  # area -> the area cell the map's (0, 0) is, fixed at its first drawing so coordinates never move as the map grows
        self.spent = {}  # place (a part a sign names, else an area id) -> decisions made there (run.py counts them); kept by a checkpoint resume (player.pkl), not in map.json
        self.visits = []  # [(decision, area id)] each arrival into an area, newest last: where the player has been, and when
        self.trail = []  # [(area, cell)] the cells stood on in order, newest last (the last 200): the path drawn on the pictures
        self.known, self.met, self.gave_up, self.talked, self.asked_at = Things(), set(), set(), set(), set()  # what each look turned out to be (play gives the shared one); the tracks that showed a text; what an exploring walk already stopped for; the signs it went to read; the cells shown to the model
        self.signs, self.unnamed = {}, []  # (area, cell) -> {name, ends, text} of a sign that names where it stands; [(area, cell, text)] texts pressed out of a fixed thing whose names nobody listed yet
        self.rebased = {}  # area -> (dx, dy, decision): the map grew left or up and its numbers moved by dx, dy then
        self.no_door = set()  # (area, cell) of a door a walk went into and nothing cut: not a door to try again (Map.unentered)

    # ---- areas and cells ----
    def _mint(self):
        ident = f"a{len(self.areas) + 1}"; self.areas[ident] = _Area(ident)
        return ident

    def _here(self): return self.areas[self.area]

    def _cell(self, c, r): return (self.pos[0] + c - PLAYER[0], self.pos[1] + r - PLAYER[1])

    def see(self, view, step, tracks=(), frame=None):
        """Store each visible cell's look. `tracks`: (id, (col, row)) of tracker tracks on screen; when none are given, the sprites are found here (`_sprites`). The sprite cells, the player's and the head above it are not tiles: they are not voted. `frame`: the picture of
        `view`, so the net can be asked about a cell on it."""
        if frame is not None: self.frame = frame
        self._resumed(view)
        if self.boxed and self.area and view.layout == "open":  # a picture after a menu pick: the room again if its cells agree, else nothing is written
            found = self._returned(view)
            if found: self.boxed = None; self._start(*found, view, step)
            elif self.held_box: edge, self.boxed = self.boxed, None; edge.tally["cut"] += 1; self._cut(edge, view, step, jumped=True)  # other ground after a box: the cut was an exit (Oak's escort into the lab)
            else: self.view, self.step = view, step; return 0
        if self.area is None:
            if self.pending and view.layout != "open": self.view, self.step = view, step; return 0  # a box covers the tiles: wait for the first open view
            found = self.identify(view) if self.pending else None
            if self.pending and not found: self.pending = False; self.lost(view, step); return 0  # nothing known here: a fresh area (lost sees the view)
            self.pending = False
            self._start(*found, view, step) if found else self._start(self._mint(), tuple(view.pos), view, step)
        area, new = self._here(), 0
        self.view, self.step = view, step
        if view.layout != "open": return 0  # a box (dialogue, menu, battle) covers tiles: nothing on this screen is a cell look
        if not self.boxed: self._carry(self.pos, (view.pos[0] + self.origin[0], view.pos[1] + self.origin[1]))  # the screen scrolled with no press of ours: the game moved the player
        if tracks: self.masked = {PLAYER, HEAD} | {tuple(at) for _, at in tracks}
        else: tracks, self.masked = self._sprites(view, area)
        for r in range(ROWS):
            for c in range(COLS):
                if (c, r) in self.masked: continue
                at = self._cell(c, r)
                if at not in area.cells:
                    new += 1
                v = area.votes.setdefault(at, Counter()); v[view.cells[r][c]] += 1
                area.cells[at] = view.cells[r][c] if at not in area.cells or v[view.cells[r][c]] >= v[area.cells[at]] else area.cells[at]
                if hasattr(frame, "crop"): area.tiles[at] = frame.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16))
        area.walked.add(self.pos); area.stood[self.pos] += 1
        if not self.trail or self.trail[-1] != (self.area, self.pos): self.trail.append((self.area, self.pos)); del self.trail[:-200]
        self._track(tracks, view, step)
        return new

    def _carry(self, a, b):
        """The player went from `a` to `b` without a press that measured it (the scroll tracker saw it): stand at `b`, mark both ends walked (and the cells between on a straight line) and count the cells moved in `carried`."""
        a, b = tuple(a), tuple(b)
        if a == b or not self.area: return
        area = self._here(); self.pos = b
        if (a[0] == b[0]) != (a[1] == b[1]): self.facing = ("DOWN" if b[1] > a[1] else "UP") if a[0] == b[0] else ("RIGHT" if b[0] > a[0] else "LEFT")  # a straight walk the game made turns the player too (RAM: Oak's walk back left it facing UP, the map said DOWN 6 of 20 times)
        line = [(a[0], y) for y in range(min(a[1], b[1]), max(a[1], b[1]) + 1)] if a[0] == b[0] else [(x, a[1]) for x in range(min(a[0], b[0]), max(a[0], b[0]) + 1)] if a[1] == b[1] else [a, b]
        area.walked.update(line); area.carried += abs(a[0] - b[0]) + abs(a[1] - b[1])

    def _sprites(self, view, area):
        """([(id, (col, row))], masked cells): a cell (not the player's or HEAD) whose look is not its stable majority (>= 3 votes, STAND) is a sprite, unless the cell below is one too: then it is that sprite's head. A sprite also masks the cell above it. Each sprite keeps the id of the nearest track of this area within 2 cells (Chebyshev), else gets a new one."""
        skip = {PLAYER, HEAD}
        cand = set()
        for r in range(ROWS):
            for c in range(COLS):
                at = self._cell(c, r); v = area.votes.get(at); look = view.cells[r][c]
                if (c, r) not in skip and v and sum(v.values()) >= 3 and area.cells.get(at) != look and v[area.cells[at]] >= STAND * sum(v.values()): cand.add((c, r))
        sprites = [(c, r) for c, r in sorted(cand) if (c, r + 1) not in cand]
        masked = skip | cand | {(c, r - 1) for c, r in sprites}
        dist = lambda a, b: max(abs(a[0] - b[0]), abs(a[1] - b[1]))
        free, tracks = {i: t.pos for i, (t, _) in self.tracked.items() if t.area == area.id}, []
        for c, r in sprites:
            at = self._cell(c, r)
            hit = min(free, key=lambda i: dist(free[i], at), default=None)  # greedy nearest match, upgrade if NPCs cross
            if hit is not None and dist(free[hit], at) <= 2: del free[hit]; ident = hit
            else: self.sprites_seen += 1; ident = f"t{self.sprites_seen}"
            tracks.append((ident, (c, r)))
        return tracks, masked

    def _track(self, tracks, view, step):
        area, seen = self._here(), set()
        for ident, (c, r) in tracks:
            pos, old = self._cell(c, r), self.tracked.get(ident)
            if old and old[0].area == area.id and old[0].pos != pos:
                self.track_kind[ident] = ["person", "confirmed"]  # it moved on its own
                dx, dy = pos[0] - old[0].pos[0], pos[1] - old[0].pos[1]
                if abs(dx) + abs(dy) == 1: self.heading[str(ident)] = next(d for d, v in DELTA.items() if v == (dx, dy))
            kind, source = self.track_kind.get(ident, (None, ""))
            self.tracked[ident] = [Thing(str(ident), area.id, pos, view.cells[r][c], kind, source, step), 0]; seen.add(ident)
        for ident, entry in list(self.tracked.items()):
            thing = entry[0]
            if ident in seen or thing.area != area.id: continue
            if thing.pos == self.pos: del self.tracked[ident]; self.track_kind.pop(ident, None); continue  # the player walked onto it: it was not there, its label was wrong
            c, r = thing.pos[0] - self.pos[0] + PLAYER[0], thing.pos[1] - self.pos[1] + PLAYER[1]
            if 0 <= c < COLS and 0 <= r < ROWS:
                entry[1] += 1
                if entry[1] >= GONE_VIEWS: del self.tracked[ident]

    def confirm(self, area, at):
        """A tracked sprite standing on `at` (the cell A was pressed facing, which showed text) is confirmed as its kind, a person when it had none."""
        for ident, (t, _) in self.tracked.items():
            if t.area == area and t.pos == tuple(at): self.met.add(ident); self.track_kind[ident] = [t.kind or "person", "confirmed"]; t.kind, t.source = self.track_kind[ident]

    def nothing(self, area, at, d, step):
        """A press facing `d` from `at` showed nothing: its edge keeps the step (`emptied`), a tracked sprite on the faced cell is gone, and the cell's votes go: what it shows from now on is its look (an emptied table spot differs from the old majority and was read as a sprite)."""
        faced = (at[0] + DELTA[d][0], at[1] + DELTA[d][1])
        self.edge(area, at, d).none_at = max(step, 1)  # step 0 would read as 'never'
        for ident, (t, _) in list(self.tracked.items()):
            if t.area == area and t.pos == faced: del self.tracked[ident]; self.track_kind.pop(ident, None)
        self.areas[area].votes.pop(faced, None)  # what the cell shows from now on is its look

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

    def _returned(self, view):
        """(area, position) when the box over this area closed on it again, else None: `identify` says so, or it knows no place and HELD of the cells agree where the player stood when the box opened.
        The lab after the rival battle agreed on 76% there (the rival and a ball were gone) and was explored a second time as a new place; no other room came over 62% of the lab."""
        agree, n = self._agree(self._here(), self.pos, view)
        if n >= MIN_OVERLAP and agree >= AGREE * n: return self.area, self.pos  # nobody walks under a box: this spot first, others may look the same
        fit = lambda area: max(((g / n, p) for g, n, p in self._fits(area, view) if n >= MIN_OVERLAP and g >= AGREE * n), default=None)
        own, found = fit(self._here()), self.identify(view)
        if own and (not found or own[0] >= fit(self.areas[found[0]])[0]): return self.area, own[1]  # as good a fit here as anywhere: not another place that was stored twice
        if found: return None
        return (self.area, self.pos) if n >= MIN_OVERLAP and agree >= HELD * n else None

    def _fresh(self, view, step):
        """Mint an area for a view that matched nothing (or several atlas areas: they become its candidates) and stand in it."""
        ident = self._mint(); self.areas[ident].cands = {a: (p[0] - view.pos[0], p[1] - view.pos[1]) for a, p in self.ambiguous}; self.ambiguous = []
        self._start(ident, tuple(view.pos), view, step)

    def _resumed(self, view):
        if self.resume: self.resume = False; self.origin = (self.pos[0] - view.pos[0], self.pos[1] - view.pos[1])  # restored: the exact position is kept, the first view only sets the origin

    def relocate(self, view):
        """After the game may have walked the player itself (a script under a text box), which the odometer can miss: move the player to the cell of this area the
        screen fits best, when it fits better than where the odometer says. Any game: only the stored cell looks are compared. Returns (old, new) or None."""
        if not self.area or view.layout != "open": return None
        here = self._here()
        best = max(((a, p) for a, n, p in self._fits(here, view) if n >= MIN_OVERLAP and a >= AGREE * n), default=None)
        if not best or best[1] == self.pos or best[0] <= self._agree(here, self.pos, view)[0]: return None
        old, self.pos = self.pos, best[1]
        self.origin = (self.pos[0] - view.pos[0], self.pos[1] - view.pos[1])
        self.see(view, self.step)
        return old, self.pos

    # ---- movement ----
    def edge(self, area, at, d): return self.edges.setdefault((area, tuple(at), d), Edge(area, tuple(at), d, self.step))

    def turned(self, area, at, d):
        """Most presses of this edge, at least two, ended with the player turned back by a text, in this epoch (once is no proof: a scene that began by itself during a step shut the player in for 35 decisions): not tested, not counted untried, not walked across until the world changes."""
        e = self.edges.get((area, tuple(at), d))
        return bool(e) and e.frozen == self.epoch and e.tally["turned back"] > 1 and e.tally["turned back"] > e.tally["moved"] + e.tally["cut"] + e.tally["blocked"]

    def turn_back(self, area, at, d, text, again=False):
        """A press of this edge opened a text and the player ended where it started or behind: one `moved`/`blocked` press becomes `turned back`. `again`: the text was read before, so it counts as the second time."""
        e = self.edge(area, at, d)
        for k in ("moved", "blocked"):
            if e.tally[k]: e.tally[k] -= 1; break
        e.tally["turned back"] += 1 + again; e.back, e.frozen = text, self.epoch

    def shut(self, area, at, d):
        """Most presses of this edge bumped (a stray move or bump does not outvote the rest), or turned the player back."""
        e = self.edges.get((area, tuple(at), d))
        return bool(e) and (e.tally["blocked"] > e.tally["moved"] + e.tally["cut"] or self.turned(area, at, d))

    def maybe_out(self, area, at, d):
        """The edge (cell, direction) was never pressed here and the look ahead cut OUT_CUTS or more times when pressed that way (any run): a way out to test, whatever its walls vote."""
        ahead = self._look(area, (at[0] + DELTA[d][0], at[1] + DELTA[d][1]))
        e = self.edges.get((area, tuple(at), d))
        led = getattr(self.looks, "led_out", None)  # a look table without per-look cut counts knows no way out
        return bool(led and ahead and not (e and e.tries) and not self.turned(area, at, d) and led(ahead, d) >= OUT_CUTS)

    def arrivals(self, area):
        """Cells of `area` a cut landed on: stairs or a mat the player came in by, which lead back."""
        return {tuple(e.to_pos) for e in self.edges.values() if e.to_area == area and e.to_pos and e.area != area}

    def way_in(self, area):
        """{cell: area} of the cells around where the player came into `area` from a drawn place by a move: the landing cell and the cell behind it (a door the player walked out of).
        Measured from the cut; the picture tags them and the object namer leaves them alone."""
        out = {}
        for e in self.edges.values():
            if e.to_area == area and e.to_pos and e.area != area and e.dir in DELTA and e.area in self.areas and self.areas[e.area].cells:
                land = tuple(e.to_pos); out[land] = e.area; out.setdefault((land[0] - DELTA[e.dir][0], land[1] - DELTA[e.dir][1]), e.area)
        return out

    def danger(self, area=None):
        """Cells of `area` that lead somewhere else: the cell each known way out walks into, and the cells a cut landed on (the stairs you arrive standing on). A walk avoids them."""
        area = area or self.area
        return {(e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) for e in self.exits(area) if e.dir in DELTA} | self.arrivals(area) | set(self.way_in(area))

    def back_edges(self, area):
        """The cuts that landed in `area` from a place it has no known exit to: the way back out of `area` is not yet known as an exit."""
        known = {e.to_area for e in self.exits(area)}
        return [e for e in self.edges.values() if e.to_area == area and e.to_pos and e.area != area and e.area not in known and e.area in self.areas and self.areas[e.area].cells and e.dir in DELTA]

    def at(self):
        """'(x,y)': where the player stands in the numbers of this area's map (Map.ascii), '' before the area was drawn."""
        a = self.anchor.get(self.area)
        return f"({self.pos[0] - a[0]},{self.pos[1] - a[1]})" if a else ""

    def under(self):
        """The look of the cell the player stands on, if it was seen from elsewhere (the player's own sprite covers it on screen)."""
        return self._here().cells.get(tuple(self.pos)) if self.area else None

    def moved(self, direction, outcome, view, step, frame=None):
        """One press (any key). A cut after a press made on a menu or a text box is held (`boxed`) like a cut into a box: a picture such as a trainer card is not a place.
        Position is the view's: the odometer's summed moves since the last cut plus this area's origin, so a one-cell step,
        a ledge jump and a scripted walk all land right. A move, a bump or a cut tallies the edge pressed (cell, direction); a cut also identifies or
        mints the arrival area and makes the edge an exit. 'event' changes nothing else."""
        if frame is not None: self.frame = frame
        self._resumed(view)
        if self.area is None: self.see(view, step, frame=frame)
        if self.area is None: return
        before = self.pos
        if direction in DELTA: self.facing = direction
        cut = outcome == "cut" or view.area_cut
        what = "cut" if cut else outcome
        edge = self.edge(self.area, before, direction) if what in ("moved", "blocked", "cut") and (direction in DELTA or cut) else None
        from_box = bool(self.view) and self.view.layout != "open"  # the press was made on a menu or a text box
        if self.boxed and not cut and direction in DELTA and view.layout == "open":  # a picture is held: a bump on it is no wall, a move that moved the player says it was the world after all
            if what == "moved":
                edge, self.boxed = self.boxed, None; found = self._returned(view)
                if found: self._start(*found, view, step)
                else: edge.tally["cut"] += 1; self._cut(edge, view, step, jumped=True)
                self.see(view, step, frame=frame)
            return
        if cut and (view.layout != "open" or from_box and not view.walked):  # a cut into a box (battle, menu) is a screen change, not an area change: hold area and position, the edge waits; a walk into it (Oak's escort) is not
            if not self.boxed: self.boxed, self.held_box = edge, view.layout != "open"
        elif cut and self.boxed:  # the box closed: the same area if its stored cells agree with what is on screen, else the cut was an exit after all
            edge, self.boxed = self.boxed, None
            found = self._returned(view)
            if found: self._start(*found, view, step)
            else: edge.tally["cut"] += 1; self._cut(edge, view, step, jumped=True)
        else:
            self.boxed = None
            if edge: edge.tally[what] += 1
            if cut: self._cut(edge, view, step)
            else: self.pos = (view.pos[0] + self.origin[0], view.pos[1] + self.origin[1])
        self.see(view, step, frame=frame)

    def _start(self, area, pos, view, step):
        if area != self.area: self.visits.append((step, area))  # an arrival (a cut, a new area, the first view): not a return to the same area after a box
        self.area, self.pos = area, pos
        self.origin = (pos[0] - view.pos[0], pos[1] - view.pos[1])

    def _cut(self, edge, view, step, jumped=False):
        """The player is somewhere else: a known area or a fresh one, and `edge` led there. `jumped`: a box closed on other ground (a lost battle sends the player home), so no door has to link the two."""
        self.left[edge.area] = step; self.came = edge
        found = self._stored(edge, view) or self.identify(view, skip=edge.area)  # a cut never lands in the area it left: stairs and doors lead elsewhere, and rooms share floor looks
        if found and not self._stored(edge, view) and not self._linked(found[0], edge) and not (jumped and self._whole(*found, view)): found = None  # two houses share every look: a known area is only re-entered by a door it was left by
        if found: self._start(*found, view, step)
        else: self._fresh(view, step)
        self.arrived = bool(found)
        self._carry(self.origin, self.pos)  # the screen scrolled after the blank (an escort, a scripted walk in): the player walked from the entry to here
        edge.to_area, edge.to_pos = self.area, self.pos
        fresh = self.areas.get(edge.area)
        if fresh and fresh.cands and found:  # standing in a fresh area that several atlas areas matched: the one with an atlas exit here to where this cut went is it
            hit = [x for x, off in fresh.cands.items() if (e := self.edges.get((x, (edge.pos[0] + off[0], edge.pos[1] + off[1]), edge.dir))) and e.to_area == self.area]
            if len(hit) == 1: self._join(fresh.id, hit[0], fresh.cands[hit[0]])

    def _whole(self, area, pos, view):
        """Nearly the whole screen is known there and fits: 80 of its 90 cells stored, 90% alike. None of 769 screens fitted a place it was not in so well."""
        agree, n = self._agree(self.areas[area], pos, view); return n >= 80 and agree >= .9 * n

    def _linked(self, area, edge):
        """A cut across `edge` may land in the known `area` only when `area` has an exit into the place the edge leaves that came out within LINK steps of the edge's cell, or `area` has
        no exit measured at all (an atlas area, or one never left by a door): looks alone cannot tell two rooms built from the same tiles apart (Blue's house matched the bedroom; any distance let a
        Viridian house be the player's own, vb8_2). Not one step: the landing cell is carried by the scroll after the blank and a door mat is two cells wide (the shop's exit was 4 from where it was entered, vb7_1)."""
        out = [e for e in self.exits(area) if e.dir in DELTA]
        return (not out or any(e.to_area == edge.area and e.to_pos and abs(e.to_pos[0] - edge.pos[0]) + abs(e.to_pos[1] - edge.pos[1]) <= LINK for e in out)
                or any(e.to_area == edge.area and e.dir not in DELTA for e in self.exits(area)))  # the room was entered on a scripted walk (Oak's escort): no door cell to compare, the link is the walk (vb20_1 made the town new on leaving the lab, then every room after it)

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
        t.name = t.name or f.name; self.signs = {((target, mv(c)) if a == fresh else (a, c)): s for (a, c), s in self.signs.items()}
        for key, e in list(self.edges.items()):
            if e.to_area == fresh: e.to_area, e.to_pos = target, mv(e.to_pos)
            if e.area != fresh: continue
            del self.edges[key]; e.area, e.pos = target, mv(e.pos)
            old = self.edges.setdefault((target, e.pos, e.dir), e)
            if old is not e: old.tally += e.tally; old.asked += e.asked; old.failed += e.failed; old.said = old.said or e.said; old.opens = old.opens or e.opens; old.again += e.again; old.read_at, old.none_at = max(old.read_at, e.read_at), max(old.none_at, e.none_at); old.back, old.frozen = old.back or e.back, max(old.frozen, e.frozen); old.to_area, old.to_pos = old.to_area or e.to_area, old.to_pos or e.to_pos
        if fresh in self.left: self.left[target] = max(self.left.pop(fresh), self.left.get(target, 0))
        for entry in self.tracked.values():
            if entry[0].area == fresh: entry[0].area, entry[0].pos = target, mv(entry[0].pos)
        if self.area == fresh: self.area, self.pos, self.origin = target, mv(self.pos), (self.origin[0] + off[0], self.origin[1] + off[1])
        self.visits = [(d, target if a == fresh else a) for d, a in self.visits]

    def lost(self, view, step):
        """Continuity broke (a restored checkpoint after a diverged window): start a new area; nothing is joined and no exit is recorded."""
        self.boxed = None; self._fresh(view, step); self.see(view, step)

    # ---- names ----
    def signed(self, area, cell, name, ends, text):
        """A sign read at `cell` of `area` names the ground it stands on (signs.heading): kept with the other ends its road leads to and its whole text."""
        if not name or area not in self.areas: return
        a = self.areas[area]; self.signs[(area, tuple(cell))] = {"name": name, "ends": list(ends), "text": text}; a.name = a.name or name
        hit = [x for x in a.cands if name in (self.areas[x].name, *self.areas[x].names.values())]  # a fresh area standing where several atlas areas matched: the name settles which
        if len(hit) == 1: self._join(area, hit[0], a.cands[hit[0]])

    def named(self, area):
        """{name: cell of its first sign} of the signs read in `area`, in the order read."""
        out = {}
        for (a, cell), sign in self.signs.items():
            if a == area: out.setdefault(sign["name"], cell)
        return out

    def labelled(self, area=None):
        """[(cell, label, look)] of the cells of `area` whose look has written words (Things.label), nearest to the player first."""
        area = area or self.area
        if area not in self.areas: return []
        pos = self.pos if area == self.area else (0, 0)
        out = [(at, self.known.label(look), look) for at, look in self.areas[area].cells.items() if self.known.label(look)]
        return sorted(out, key=lambda t: abs(t[0][0] - pos[0]) + abs(t[0][1] - pos[1]))

    def region(self, area=None, pos=None):
        """The name whose part of `area` the cell lies in (signs.split), None before signs with two names were read there: how far one name reaches is not known."""
        area = area or self.area; a, pos = self.areas[area], tuple(pos or (self.pos if area == self.area else (0, 0)))
        here = {cell: s["name"] for (x, cell), s in self.signs.items() if x == area}
        if len(set(here.values())) < 2: return None
        if a.split_at != (len(a.cells), len(here)): a.names, a.split_at = split(a.cells, here), (len(a.cells), len(here))
        return a.names.get(pos) or a.names[min(a.names, key=lambda c: abs(c[0] - pos[0]) + abs(c[1] - pos[1]))]

    def unfound(self):
        """{name: (area, the road whose sign names it, that road's known other end or "", the side it likely lies or "")}: places signs lead to that no sign read so far stands in. The side is the one away from
        the known end: right for 8 of the 10 ends of the road signs that name two towns."""
        have, out = {_key(s["name"]) for s in self.signs.values()}, {}
        for (area, cell), sign in self.signs.items():
            for end in sign["ends"]:
                if _key(end) in have or end in out: continue
                known = next(((s["name"], c) for (a, c), s in self.signs.items() if a == area and s["name"] != sign["name"] and _key(s["name"]) in map(_key, sign["ends"])), None)
                dx, dy = (cell[0] - known[1][0], cell[1] - known[1][1]) if known else (0, 0)
                out[end] = (area, sign["name"], known[0] if known else "", (("east" if dx > 0 else "west") if abs(dx) > abs(dy) else "south" if dy > 0 else "north") if known else "")
        return out

    def toward(self, edges, side):
        """`edges` [(steps, cell, direction)] with those that lie further toward `side` first: the steps to one minus PULL times the cells it gains that way. No edge is ruled out, so a walk round a fence goes on.
        Simulated from a sign to the next area over 42 pairs of areas no run had visited: 33 steps at the median, 126 nearest first."""
        (vx, vy), (px, py) = next(v for d, v in DELTA.items() if SIDE[d] == side), self.pos
        return sorted(edges, key=lambda u: u[0] - PULL * ((u[1][0] + DELTA[u[2]][0] - px) * vx + (u[1][1] + DELTA[u[2]][1] - py) * vy))

    def target(self, place):
        """(area, name or None) of what explore can be asked for: an area id, a name a sign gave to a part of one, or a place a sign only leads to; None when it is none of them."""
        if place in self.areas: return place, None
        return next(((a, place) for a in self.areas if place in self.named(a)), None) or ((self.unfound()[place][0], place) if place in self.unfound() else None)

    def pool(self, area, name=None, start=None, edges=None):
        """The untried edges of `area` that explore works on for `name`: all of them without one, those in its part of the area, or (a place only named on a sign) those toward where it likely lies.
        `edges`: the untried edges when the caller has them (on a map of 2,300 cells finding them takes a third of a second)."""
        edges = self.untried(area, start=start) if edges is None else edges
        if name is None: return edges
        if name in self.named(area): return [u for u in edges if self.region(area, u[1]) in (None, name)]
        road, side = self.unfound().get(name, ("", "", "", ""))[1::2]
        return self.toward(edges, side) if side else [u for u in edges if self.region(area, u[1]) in (None, road)]

    # ---- queries ----
    def exits(self, area=None): return [e for e in self.edges.values() if e.to_area and area in (None, e.area)]

    def things(self, area=None):
        """Tracked sprites first, then the odd ones out (rare), then the labelled cells: one record per cell."""
        area = area or self.area
        out = [t for t, _ in self.tracked.values() if t.area == area]
        if self.looks and area in self.areas:
            odd, doors = self.odd(area), self.doored(area)
            out += [Thing(f"{area}@{at[0]},{at[1]}", area, at, look, "object", "rare", self.step) for _, at, look in odd if tuple(at) not in {tuple(t.pos) for t in out}]
            seen = {tuple(at) for _, at, _ in odd} | {tuple(t.pos) for t in out}  # a sprite's cell is the sprite, not its tile's label
            for at, look in self.areas[area].cells.items():
                if tuple(at) in seen: continue
                kind, source, _ = self.kind(area, at, doors)
                if kind in LABELLED and source != "contradicted": out.append(Thing(f"{area}@{at[0]},{at[1]}", area, at, look, kind, source, self.step))
        return out

    def ascii(self, reach=(10, 8), now=None):
        """The player's area as text, from what was measured: '@' the player, '.' floor (stood on or believed), '#' a wall or something solid, '?' not known, '*' a person, object
        or sign nobody pressed A at, and letters for exits and for things that showed a text, explained in the legend. A wall only by its look, whose look cut the way it would be
        pressed from here (`maybe_out`), is '?': untested. Names only from game text. (0, 0) is the top left of the area's first drawing (`anchor`), so a cell keeps its numbers;
        `reach` cells around the player at most; `self.shown` keeps the origin, the shown range, glyphs and lettered exits so an action can be read back in this area's frame.
        Each way out names where it led (`describe`); the exit to the place the player came from is marked with how long ago they arrived here (`now`: the decision, default `self.step`)."""
        if self.area is None: self.shown = None; return ""
        now = self.step if now is None else now
        came = next((a for _, a in reversed(self.visits) if a != self.area), None)  # the place of the previous visit
        arrived = next((d for d, a in reversed(self.visits) if a == self.area), now)  # the decision this area was entered
        a, (px, py), out = self.areas[self.area], self.pos, {}
        exits, best = {}, {}
        for e in self.exits(self.area):
            if e.dir in DELTA and e.n >= best.get((e.to_area, e.dir), e).n: best[(e.to_area, e.dir)] = e
        letters = iter("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        for e in sorted(best.values(), key=lambda e: (e.pos, e.dir)):
            at = (e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]); exits[at] = (next(letters), e)
        said, empty = {}, self.emptied(self.area)
        for e in sorted(self.edges.values(), key=lambda e: e.read_at):
            at = (e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) if e.dir in DELTA else None
            if e.area == self.area and e.asked["text"] and e.said and at and at not in exits and at not in empty: said[at] = e
        said = {at: ("!", e) for at, e in said.items()}  # its own mark: a letter is a way out
        blocked = self.bumped(self.area)
        trk = {}  # a tracked sprite's cell: its kind letter, a guess with ?, or '*' while it has no kind
        for ident, (t, _) in self.tracked.items():
            if t.area == self.area:
                kind, source = self.track_kind.get(ident, (None, ""))
                trk[t.pos] = NAMED.get(kind, "*") if source != "guess" else "*"  # the eyes' guess is not a fact: unchecked until A or a move confirms it
        been = {*a.walked, *exits, *said, *trk, (px, py)}  # the room as far as the player got, and 2 cells round it: drawn whole when it fits (vb24_1: Oak 9 rows above the lab door, never drawn)
        bx0, by0, bx1, by1 = min(c[0] for c in been) - 2, min(c[1] for c in been) - 2, max(c[0] for c in been) + 2, max(c[1] for c in been) + 2
        whole = bx1 - bx0 <= 2 * reach[0] and by1 - by0 <= 2 * reach[1]
        near = lambda c: abs(c[0] - px) <= reach[0] and abs(c[1] - py) <= reach[1] or whole and bx0 <= c[0] <= bx1 and by0 <= c[1] <= by1
        cells = [c for c in {*a.cells, *been, *blocked} if near(c)]
        x0, y0, x1, y1 = min(c[0] for c in cells), min(c[1] for c in cells), max(c[0] for c in cells), max(c[1] for c in cells)
        share, odd, walk = Counter(a.cells.values()), {at: rank for rank, _, at, _, i in self.to_try() if i is None}, self._search(self.area, cross=False)[1]
        touch = lambda c: c in walk or any((c[0] + dx, c[1] + dy) in walk for dx, dy in DELTA.values())  # a cell the player can walk onto or bump from where it can go
        maybe = {(c[0] + dx, c[1] + dy): d for c in walk for d, (dx, dy) in DELTA.items() if self.maybe_out(self.area, c, d)}  # a wall by its look that cut that way before: untested, not '#'
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                c = (x, y); k = self.kind(self.area, c); b = self.believe(self.area, c)[0] if c in a.cells else "unknown"
                out[c] = (trk[c] if c in trk else exits[c][0] if c in exits else said[c][0] if c in said
                          else "+" if c in a.walked and share[a.cells.get(c)] <= 2 and c in a.cells else "." if c in a.walked else "*" if c in blocked and c in odd else "#" if c in blocked
                          else "?" if c not in a.cells else NAMED[k[0]] if k[0] in NAMED and k[1] not in ("contradicted", "guess") else "*" if k[0] in NAMED and k[1] == "guess" or c in odd and (b != "unknown" or odd[c] < 2)
                          else "+" if b != "wall" and share[a.cells[c]] <= 2 and touch(c) else "." if b in WALK else "?" if b == "unknown" or c in maybe else "#")
        for c, _, _ in self.labelled():
            if out.get(c) in ("#", "*", "?", "."): out[c] = "n"  # a written name on the map: its own mark, over the plain look
        for c in self.way_in(self.area):  # the door the player came out of (behind the landing): the way back, never a thing to talk to
            if c in out and c not in exits and c not in self.arrivals(self.area): out[c] = "<"
        rare = {c for c, g in out.items() if g == "+"}  # the player's own cell included: standing on a mat hides its '+' under the '@'
        out[(px, py)] = "@"
        marks, count = {}, Counter()  # every +, !, * and kind letter gets a number (+1, p2): an action names the mark, not coordinates; a way-out letter is its own mark
        for c in sorted(out, key=lambda c: (c[1], c[0])):
            g = out[c]
            if c in exits: marks[g] = c
            elif g[:1] in "+!*<n" + "".join(NAMED.values()):
                count[g[0]] += 1; ident = f"{g[0]}{count[g[0]]}"; marks[ident] = c; out[c] = ident + g[1:]
        inner = [c for c, g in out.items() if g not in "#?"]  # crop to what is not wall or unknown, one cell around: a house's black void is no use to read
        x0, y0 = max(x0, min(c[0] for c in inner) - 1), max(y0, min(c[1] for c in inner) - 1)
        x1, y1 = min(x1, max(c[0] for c in inner) + 1), min(y1, max(c[1] for c in inner) + 1)
        out = {c: g for c, g in out.items() if x0 <= c[0] <= x1 and y0 <= c[1] <= y1}
        known = {*a.cells, *a.walked, *exits, *blocked, (px, py)}
        mx, my = min(c[0] for c in known), min(c[1] for c in known)
        ax, ay = self.anchor.setdefault(self.area, (mx, my))  # (0, 0) is the top-left cell known: no number is negative (models count columns from the left edge)
        if mx < ax or my < ay:  # the place grew left or up: every number moves, said once in the legend
            self.rebased[self.area] = (ax - min(ax, mx), ay - min(ay, my), now); ax, ay = self.anchor[self.area] = (min(ax, mx), min(ay, my))
        w = max(len(str(v)) for v in (x0 - ax, x1 - ax, y0 - ay, y1 - ay)) + 1
        w = max(w, max(len(g) for g in out.values()) + 1)  # a mark ('+1', 'p2?') needs room beside its neighbours
        lines = [" " * w + "".join(str(x - ax).rjust(w) for x in range(x0, x1 + 1))]
        lines += [str(y - ay).rjust(w) + "".join(out[(x, y)].rjust(w) for x in range(x0, x1 + 1)) for y in range(y0, y1 + 1)]
        legend = [f"@ = you at ({px - ax},{py - ay}), facing {self.facing}. # wall, . floor, ? not tested, * nobody pressed A at it yet, ! gave a text (below), + odd-looking, not known yet what it is, n a written name on the map, < the way you came in, p person, a letter A B C: a way out. Use these marks in actions."]
        ago = "this decision" if now == arrived else f"{now - arrived} decision{'s' * (now - arrived != 1)} ago"
        def way(l, at, e):
            walk = f"walking {e.dir} from ({e.pos[0] - ax},{e.pos[1] - ay}) crossed {e.n} of {e.tries} times"
            if e.to_area == came: return f"{l} ({at[0] - ax},{at[1] - ay}): {walk} -> back to {self.describe(e.to_area, e.to_pos)} (you came in here {ago})"
            return f"{l} ({at[0] - ax},{at[1] - ay}): way out to {self.describe(e.to_area, e.to_pos)}, {walk}"
        if self.area in self.rebased and now - self.rebased[self.area][2] <= 10:
            dx, dy, when = self.rebased[self.area]; legend.append(f"The map grew left or up at decision {when}: every x,y here moved by +{dx},+{dy}; numbers written before that are off by that much.")
        legend += [way(l, at, e) for at, (l, e) in exits.items() if near(at)]
        legend += [f"({e.to_pos[0] - ax},{e.to_pos[1] - ay}): the way back to {self.describe(e.area)} (you came in here; you came out walking {e.dir}, so going back is likely walking {OPPOSITE[e.dir]} from here)"
                   for e in self.back_edges(self.area) if near(tuple(e.to_pos))]
        legend += [f'{l} ({at[0] - ax},{at[1] - ay}): pressing A facing it showed "{" ".join(e.said.split())[:80]}" ({e.asked["text"]}x)' for at, (l, e) in said.items() if near(at)]
        self.shown = {"origin": (ax, ay), "range": ((x0 - ax, x1 - ax), (y0 - ay, y1 - ay)), "glyphs": out, "exits": {l: e for l, e in exits.values()}, "bumped": blocked,
                      "rare": {c for c in rare if c in out}, "maybe": maybe, "walk": walk, "marks": marks}
        return "\n".join(["Map of this place (x across, y down):", *lines, *legend])

    def describe(self, area, pos=None):
        """The place's name if the game showed one (at `pos`, else the area's), else what the eyes saw (indoors or outdoors, what it looks like: `_Area.kind`, `caption`) and what was measured:
        its known ways out (exits, and the way it was entered from a known place) and whether it is where the player started."""
        a, names = self.areas[area], list(self.named(area))
        if len(names) > 1: return f"{self.region(area, pos)} (part of {area})" if pos else f"{area} ({', '.join(names)})"
        if a.name: return f'{area} (a sign here reads "{a.name}")'
        ways = len(self.exits(area)) + len({tuple(e.to_pos) for e in self.back_edges(area)})
        parts = [*([f'you called it "{a.label}"'] if a.label else []), *([a.kind] if a.kind in ("indoors", "outdoors") else []), *([f"looks like {a.caption}"] if a.caption else []), f"{ways} way{'s' * (ways != 1)} out known" if ways else "no way out known yet"]
        if self.visits and self.visits[0][1] == area: parts.append("the place you started in")
        return f"{area} ({', '.join([*parts, 'no name read yet'])})"

    def circling(self):
        """(a, b, n) when the last n >= 4 arrivals alternate between exactly two areas a and b (nothing else in that tail), else None."""
        v = [a for _, a in self.visits]
        if len(v) < 4 or v[-1] == v[-2]: return None
        n = next((k for k, a in enumerate(reversed(v)) if a != (v[-1] if k % 2 == 0 else v[-2])), len(v))  # the alternating run from the end
        return (v[-2], v[-1], n) if n >= 4 else None

    def emptied(self, area):
        """Cells in `area` whose last A press facing them showed nothing: empty, so no mark, no sprite, not odd. (w_mark 3/3 starters vs 1/3: the model went back to such marks up to 20 times.)
        Per edge: its none_at beats the text reads of the other edges facing the cell; on the same edge none_at >= read_at counts (text then nothing in one decision: none_at is 0 once text shows).
        With no text at all, any press that showed nothing counts (older saves have no none_at)."""
        faced = {}
        for e in self.edges.values():
            if e.area == area and e.dir in DELTA: faced.setdefault((e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]), []).append(e)
        out = set()
        for at, es in faced.items():
            texts = [e for e in es if e.asked["text"] > 0]
            if any(e.none_at > 0 and e.none_at > max((f.read_at for f in texts if f is not e), default=-1) and (not e.asked["text"] or e.none_at >= e.read_at) for e in es) or (not texts and any(e.asked["none"] for e in es)): out.add(at)
        return out

    def odd(self, area=None, cap=5):
        """[(steps, cell, look)] nearest first, at most `cap`: cells the player cannot stand on whose look the area shares with at most one other cell and that touch a cell the
        player can reach (a table's objects: the starter balls). The caller lists them before the labelled groups."""
        area = area or self.area
        if area not in self.areas: return []
        a, reach, out = self.areas[area], self._search(area)[1], []
        share = Counter(a.cells.values())
        empty = self.emptied(area)
        for at, look in a.cells.items():
            if share[look] > 2 or at in a.walked or at in empty or self.believe(area, at)[0] in WALK or self.kind(area, at)[0] in LABELLED: continue
            near = [reach[n] for dx, dy in DELTA.values() if (n := (at[0] + dx, at[1] + dy)) in reach]
            if near: out.append((min(near) + 1, at, look))
        return sorted(out)[:cap]

    def to_try(self, area=None):
        """[(rank, steps, cell, look, track id or None)] best first: what in `area` can be reached, has not been pressed at, and may answer. Standing sprites; cells whose look showed a text
        before or was named a sign, however many there are (a town's 6 signs are no rare look); and any other look at most two cells share (an "item" 16 cells show was a fence). Scenery and duds are left out (Things.rank)."""
        area = area or self.area
        if area not in self.areas or (start := self.last_pos(area)) is None: return []
        a, reach, out = self.areas[area], self.reach(area, start), []
        silent = Counter((e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) for e in self.edges.values() if e.area == area and e.dir in DELTA for _ in range(e.asked["none"]))
        done = {(e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) for e in self.edges.values() if e.area == area and e.dir in DELTA and e.asked["text"]} | {at for at, n in silent.items() if n >= 2}  # one silent press is no answer (vb17_1: Oak, pressed once mid-scene, was a wall for 35 decisions); a text or a second silence is
        steps = lambda at: min((reach[n] + 1 for dx, dy in DELTA.values() if (n := (at[0] + dx, at[1] + dy)) in reach), default=None)
        stand = {tuple(t.pos): i for i, (t, _) in self.tracked.items() if t.area == area}
        for at, i in stand.items():
            look = self.tracked[i][0].look; person = self.track_kind.get(i, (None,))[0] == "person"; rank = 1 if person else self.known.rank(look)
            if i in self.met or at in done or rank is None or (n := steps(at)) is None: continue
            out.append((3 if look in self.known.tried else rank, n, at, look, i))  # one drawn alike already answered in this run: last
        share = Counter(a.cells.values())
        for at, look in a.cells.items():
            rank = self.known.rank(look)
            if rank is None or rank and share[look] > 2 and not self.known.readable(look) or at in a.walked and (share[look] > 2 or at == tuple(start)) or at in done or at in stand: continue  # walked once, now one of a kind: somebody stands there (vb19_2: Oak on a cell the opening walk crossed, never offered in 60 decisions)
            if self.believe(area, at)[0] in WALK and at not in a.walked or self.kind(area, at)[0] in ("door", "stairs") or (n := steps(at)) is None: continue  # a walked cell is floor by walking, not by its look now
            out.append((rank, n, at, look, None))
        return sorted(out, key=lambda t: t[:3])

    def faced(self, at, d):
        """The look of what stands ahead of `at`: a tracked sprite's, else the cell's own (its commonest picture, not the one on screen)."""
        cell = (at[0] + DELTA[d][0], at[1] + DELTA[d][1])
        return next((t.look for t, _ in self.tracked.values() if t.area == self.area and tuple(t.pos) == cell), None) or self._look(self.area, cell)

    def to_name(self):
        """[(cell, look)] of this place's looks with a question left (Things.asks) that can be reached, from a cell not asked about yet: never named first, then the looks fewest cells share. A sprite
        is asked about once. Also what a walk only passed: a look seen between two decisions is on no decision's screen."""
        if self.area not in self.areas or self.view is None: return []
        a, reach, out = self.areas[self.area], self.reach(self.area), {}
        share, walk = Counter(a.cells.values()), {a.cells.get(at) for at in a.walked}
        for t, _ in self.tracked.values():
            if t.area == self.area and self.known.asks(t.look) == 0: out[t.look] = (0, 0, tuple(t.pos))
        for at, look in a.cells.items():
            if look in out or look in walk or at not in a.tiles or (self.area, at) in self.asked_at or (n := self.known.asks(look)) is None or self.believe(self.area, at)[0] in WALK: continue
            if any((at[0] + dx, at[1] + dy) in reach for dx, dy in DELTA.values()): out[look] = (n, share[look], at)
        return [(at, look) for look, (_, _, at) in sorted(out.items(), key=lambda kv: kv[1])]

    def close_up(self, at, half=2):
        """The picture of cell `at` and the `half` cells around it: from the frame where they are on screen (a sprite is only there), else as last seen; black where nothing was seen."""
        size, a = 16, self.areas[self.area]; pic = Image.new("L", (size * (2 * half + 1),) * 2)
        for dy in range(2 * half + 1):
            for dx in range(2 * half + 1):
                x, y = at[0] + dx - half, at[1] + dy - half; c, r = x - self.pos[0] + PLAYER[0], y - self.pos[1] + PLAYER[1]
                tile = self.frame.crop((c * size, r * size, c * size + size, r * size + size)) if self.frame is not None and 0 <= c < COLS and 0 <= r < ROWS else a.tiles.get((x, y))
                if tile is not None: pic.paste(tile.convert("L"), (dx * size, dy * size))
        return pic

    def doored(self, area):
        """Cells where a cut was measured: an edge from or into the cell with a `cut` tally. A look alone never makes a door (one cut on the black edge look made 308 doors)."""
        out = set()
        for e in self.edges.values():
            if e.area != area or e.dir not in DELTA or not e.tally["cut"]: continue
            out.add(tuple(e.pos)); out.add((e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]))
        return out

    def steps_to(self, reach, at):
        """Steps to stand on or beside `at` over `reach` ({cell: steps}, Map.reach); None when neither is reachable."""
        return min(([reach[at]] if at in reach else []) + [reach[n] + 1 for dx, dy in DELTA.values() if (n := (at[0] + dx, at[1] + dy)) in reach], default=None)

    def unentered(self, area=None):
        """[(steps, cell)], those beside a written name first, then nearest first: cells of `area` that may be a door no press went through yet. A door is a hypothesis until a walk cuts: a look that led out somewhere before
        (measured, any run, more cuts than bumps), else one the close-up named a door that no walk into ever bumped without cutting. Never a cell with written words (a plate) or a mere rare look (in vb4_1 a house's
        walls and windows made 11 'doors'). Not a cell measured as a door (`doored`), a way out or the way in, a cell stood on, or one a walk into found shut (`no_door`)."""
        area = area or self.area
        if area not in self.areas: return []
        a, reach, doors = self.areas[area], self.reach(area, self.last_pos(area)), self.doored(area)
        skip = doors | {c for x, c in self.no_door if x == area} | set(self.way_in(area)) | {(e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) for e in self.exits(area) if e.dir in DELTA} | a.walked
        out = []
        for at, look in a.cells.items():
            if at in skip: continue
            led, shut = self.walked_into(look)
            if self.known.label(look) or not (led > shut or self.known.rows.get(look, {}).get("kind") == KINDS[3] and not shut): continue
            if (n := self.steps_to(reach, at)) is not None: out.append((n, at))
        named = {tuple(c) for c, _, _ in self.labelled(area)}
        return sorted(out, key=lambda t: (not any(abs(t[1][0] - c[0]) <= 2 and abs(t[1][1] - c[1]) <= 1 for c in named), t))  # a door beside a written name (a shop's) first

    def walked_into(self, look):
        """(cuts, bumps) of the walks toward `look` from any side, by each side's majority (Looks.expect): what walking into one like it measured (a bump that never cut: a wall, whatever it looks like)."""
        if not self.looks: return 0, 0
        n = Counter()
        for d in DELTA:
            if e := self.looks.expect(look, d): n[e[0]] += e[2]
        return n["cut"], n["blocked"]

    def _look(self, area, at): return self.areas[area].cells.get(tuple(at))

    def _fresh_caches(self):
        if self._seen != getattr(self.looks, "version", 0): self._belief.clear(); self._kind.clear(); self._seen = getattr(self.looks, "version", 0)

    def kind(self, area, at, doors=None):
        """(kind, source, strength) of what the cell is, apart from whether it blocks: a `cut` count makes a door at a cell a cut was measured from or into (stairs when the teacher said so),
        else the teacher's label (source `contradicted` when the presses say the opposite: moved against a kind nobody walks on, blocked against one they do), else ('unknown', '', 0).
        A blocked count never makes a kind: a bumped cell is a wall for `believe`, but whether it is a person or a table is what the game or a sprite said.
        `doors`: the area's cut cells (doored), when the caller has them already."""
        look = self._look(area, at)
        if look is None or not self.looks: return "unknown", "", 0
        self._fresh_caches()
        if look not in self._kind:
            votes, label = Counter(), self.looks.label(look, teacher=True)
            for d in DELTA:
                e = self.looks.expect(look, d)
                if e: votes[e[0]] += e[2]
            cut = votes.pop("cut", 0)
            if label:
                wrong = votes["blocked"] > votes["moved"] if label[0] in WALK else votes["moved"] > votes["blocked"]
                source = label[1]
                if label[0] not in WALK and source == "guess":  # a person, object or sign the teacher named: A facing it showed text confirms it; A twice with nothing and never text contradicts it
                    asked = self.looks.counts(look, "A")
                    source = "confirmed" if asked["text"] else "contradicted" if asked["none"] >= 2 else source
                found = (label[0], "contradicted" if wrong else source, 1)
            else: found = ("unknown", "", 0)
            self._kind[look] = (found, cut)
        (found, cut) = self._kind[look]
        if cut and tuple(at) in (self.doored(area) if doors is None else doors):
            return ("stairs" if (self.looks.label(look, teacher=True) or ("",))[0] == "stairs" else "door", "measured", cut)
        return found

    def believe(self, area, at):
        """(kind, source, strength) of the cell, for walking: what the look's measured presses say (source `measured`, strength = presses), else the kind a game label or a sprite gave
        it, else ('unknown', '', 0). The one belief passability, untried edges, things and the card read; movement outvotes a label."""
        look = self._look(area, at)
        if look is None or not self.looks: return "unknown", "", 0
        self._fresh_caches()
        if look not in self._belief:
            votes, label = Counter(), self.looks.label(look); kind = label[0] if label else None
            for d in DELTA:
                e = self.looks.expect(look, d)
                if e: votes[e[0]] += e[2]
            if votes["cut"]: found = ("stairs" if kind == "stairs" else "door", "measured", votes["cut"])
            elif votes["moved"] > votes["blocked"]: found = (kind if kind in WALK else "floor", "measured", votes["moved"])
            elif votes["blocked"] > votes["moved"]: found = (kind if kind and kind not in WALK else "wall", "measured", votes["blocked"])
            elif kind: found = (kind, "measured", 1)
            elif any(self._look(area, w) == look for w in self.areas[area].walked): found = ("floor", "measured", 1)  # a look the player stood on is ground, before 3 presses toward it say so
            else: found = ("unknown", "", 0)
            if found[0] == "unknown": return found  # not kept: a crop or a row may name it soon
            self._belief[look] = found
        return self._belief[look]

    def passable(self, area, at, direction, frm=None):
        """The player may stand on `at`: it was stood on, or the look table expects a press toward it (from the look stood on, `frm`) to move, or, with no such expectation, the cell is believed floor, grass, door or stairs (a guess counts)."""
        a = self.areas[area]; look = self._look(area, at)
        expect = self.looks.expect(look, direction, under=frm and self._look(area, frm)) if self.looks and look else None
        strong = lambda e: bool(e) and e[0] == "blocked" and e[1] >= .9 and e[2] >= 5
        wall = strong(expect) or bool(self.looks and look and any(strong(self.looks.expect(look, k)) for k in DELTA))  # bumped from any side
        if at in a.walked and not (wall and a.stood[at] < STOOD): return True  # a look table that strongly says wall outvotes a cell stood on once or twice
        if expect: return expect[0] == "moved"
        return self.believe(area, at)[0] in WALK

    def chance(self, at):
        """The net's chance that `at` is walkable, when it is on the frame the current view was cut from; None when there is no net or the cell is off screen."""
        view = self.view
        if not self.eyes or view is None or self.frame is None: return None
        c, r = at[0] - view.pos[0] + PLAYER[0], at[1] - view.pos[1] + PLAYER[1]
        return self.eyes.chance(self.frame, c, r) if 0 <= c < COLS and 0 <= r < ROWS else None

    def _search(self, area, goal=None, avoid=(), start=None, cross=True):
        """Cheapest route over passable cells from `start` (the player): {cell: (previous cell, direction)} and {cell: steps}. A route (`cross`) may step onto a cell nothing has
        tested at (1 - its chance) * COST steps more than a tested one, so the net costs it but never walls it; the lists that find the unknown (`cross` off) stop at its edge."""
        start = tuple(start or self.pos)
        prev, best, heap = {start: None}, {start: 0.0}, [(0.0, start)]
        people = {tuple(t.pos) for t, _ in self.tracked.values() if t.area == area == self.area and abs(t.pos[0] - self.pos[0]) <= PLAYER[0] and abs(t.pos[1] - self.pos[1]) <= PLAYER[1]}  # standing on screen now: walked round, not into (vb10_1 bumped one 55 decisions)
        while heap:
            cost, cell = heapq.heappop(heap)
            if cost > best.get(cell, float("inf")): continue
            for d, (dx, dy) in DELTA.items():
                n = (cell[0] + dx, cell[1] + dy)
                if n in avoid or n in people and n != goal: continue
                if n != goal and self.shut(area, cell, d): continue
                step = 1.0
                if n != goal and not self.passable(area, n, d, cell):
                    c = self.chance(n) if cross and self.believe(area, n)[0] == "unknown" else None
                    if c is None: continue
                    step += COST * (1 - c)
                if cost + step < best.get(n, float("inf")):
                    best[n], prev[n] = cost + step, (cell, d); heapq.heappush(heap, (cost + step, n))
        return prev, best

    def reach(self, area, start=None):
        """{cell: steps} the player can walk to in `area` without going through a known way out (a door, stairs): the lists of what is left to try stop at doors, so trying an
        edge never walks out of the place (gemma_ledger2_1211: the town's top untried edge was behind the house door, and explore walked back in)."""
        start = tuple(start or self.pos)
        return self._search(area, start=start, cross=False, avoid=self.danger(area) - self.arrivals(area) - {start})[1]

    def bumped(self, area):
        """Cells of `area` some press into them bumped (from any side, `shut`): solid, whichever side the next try comes from."""
        return {(e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) for e in self.edges.values() if e.area == area and e.dir in DELTA and self.shut(e.area, e.pos, e.dir)}


    def untried(self, area=None, start=None):
        """[(steps, cell, direction)] of edges of cells the player can reach whose cell ahead is unknown (not seen, or nothing is believed about its look) and no press has tried: the
        cell the net likes best first, then nearest. A believed floor, door or thing is not untried; a believed wall is only when its look cut that way before (`maybe_out`), and those come
        after the unknown, the rarest cell stood on first. `start`: where to count steps from in an area the player is not in."""
        area = area or self.area; out = []; share = Counter(self.areas[area].cells.values()); back = self.arrivals(area)
        solid, back_door = self.bumped(area), self.way_in(area)
        near_back = lambda at: any(abs(at[0] - b[0]) + abs(at[1] - b[1]) <= 1 and self._look(area, at) == self._look(area, b) for b in back)  # the mat the player came in on (both halves)
        for at, steps in self.reach(area, start).items():
            for d in DELTA:
                e = self.edges.get((area, at, d))
                if (e and e.tries) or self.turned(area, at, d): continue
                ahead = (at[0] + DELTA[d][0], at[1] + DELTA[d][1])
                if ahead in self.areas[area].walked: continue  # a cell the player stood on is known, though its look hides under the sprite
                if ahead in solid: continue  # bumped from another side: a wall (the step check refuses it too)
                if ahead in back_door: continue  # the door the player came out of: a known way back, not unexplored (explore walked straight back in through it)
                if self.believe(area, ahead)[0] == "unknown": out.append((0, steps, at, d))
                elif self.maybe_out(area, at, d): out.append((1000 * near_back(at) + share.get(self._look(area, at), 99), steps, at, d))  # a look that led out before: the rarest cell stood on (a mat) first, the mat the player came in on last
        likes = lambda u: self.chance((u[2][0] + DELTA[u[3]][0], u[2][1] + DELTA[u[3]][1])) or 0
        return [(n, at, d) for _, n, at, d in sorted(out, key=lambda u: (u[0], u[1], -likes(u)))]  # nearest first, the net breaks ties (likes first walked 20 steps south past an edge 5 away)

    def last_pos(self, area):
        """Where the player last stood in `area` (its own position when there), else a cell it stood on, else None."""
        if area == self.area: return tuple(self.pos)
        return next((p for a, p in reversed(self.trail) if a == area), None) or next(iter(sorted(self.areas[area].walked)), None)

    def leads(self, area):
        """{'edges': {side: [(steps, cell, dir)]}, 'things': [cell]}: what is left to try in `area`, measured. Edges: untried presses (unknown ground ahead) by the side they press toward
        (north, east, south, west). Things: what is worth a press and has had none (to_try). A place with neither has nothing untried left."""
        start = self.last_pos(area) if area in self.areas else None
        if start is None: return {"edges": {}, "things": []}
        sides = {}
        for u in self.untried(area, start=start): sides.setdefault(SIDE[u[2]], []).append(u)
        return {"edges": sides, "things": [at for rank, _, at, _, _ in self.to_try(area) if rank < 3]}

    def ways(self, area=None, start=None):
        """[(steps, cell, direction)] nearest first: edges of cells the player can reach, not pressed yet, whose pair (look stood on, look ahead, direction) the look table expects to cut: a way out
        known from other runs (a door mat and the black below it)."""
        area = area or self.area; out = []
        if not self.looks: return out
        for at, steps in self.reach(area, start).items():
            under = self._look(area, at)
            for d, (dx, dy) in DELTA.items():
                e = self.edges.get((area, at, d)); ahead = self._look(area, (at[0] + dx, at[1] + dy))
                if under and ahead and not (e and e.tries) and (x := self.looks.expect(ahead, d, under=under, pair_only=True)) and x[0] == "cut": out.append((steps, at, d))
        likes = lambda u: self.chance((u[1][0] + DELTA[u[2]][0], u[1][1] + DELTA[u[2]][1])) or 0
        return sorted(out, key=lambda u: (u[0], -likes(u)))

    def rim(self, area=None):
        """[(rarity, cell, direction)] of the room's edge: cells the player can reach with a side that is not floor and was never pressed from there, the look stood on that fewest cells share first
        (a door mat is rarer than plain floor), then nearest; a look that cut that way before (`maybe_out`) before the rest, and the cells a cut landed on (the way back) last.
        Moves only: the walk to try them (`Act.sweep`) never presses A."""
        area = area or self.area; a = self.areas[area]; steps, share, out, back = self.reach(area), Counter(a.cells.values()), [], self.arrivals(area)
        for at, n in steps.items():
            for d, (dx, dy) in DELTA.items():
                e = self.edges.get((area, at, d)); ahead = (at[0] + dx, at[1] + dy)
                if not (e and e.tries) and not self.turned(area, at, d) and ahead not in steps:
                    out.append((at in back, not self.maybe_out(area, at, d), share.get(self._look(area, at), 99), n, at, d))
        return [(r, at, d) for _, _, r, _, at, d in sorted(out)]

    def bearing(self, at, d):
        """Compass direction from the player to the cell the edge (at, d) tests, by the longer axis."""
        x, y = at[0] + DELTA[d][0] - self.pos[0], at[1] + DELTA[d][1] - self.pos[1]
        if not (x or y): return d
        return ("UP" if y < 0 else "DOWN") if abs(y) >= abs(x) else ("LEFT" if x < 0 else "RIGHT")

    def frontier(self):
        """{compass direction: [(steps, cell, direction)] nearest first} of the untried edges in the player's area: by the side the unknown lies on (the edge's direction) when
        that side is away from the player, else by bearing. A gap in the top fence up and to the right is north, not east."""
        out = {}
        for u in self.untried():
            (x, y), d = u[1:]
            away = DELTA[d][0] * (x + DELTA[d][0] - self.pos[0]) + DELTA[d][1] * (y + DELTA[d][1] - self.pos[1]) > 0
            out.setdefault(d if away else self.bearing(u[1], d), []).append(u)
        return out

    def trip(self, goal):
        """(steps, legs) from the player's area to area `goal` over recorded exits: legs are [(area, exit cell, direction)], the cheapest by steps inside each area
        (an exit that failed more often than it cut is not used; a room left but never entered by a walk is entered where it let out, pressing the other way: vb10_1 could not go back to the lab
        it was escorted into); ([] legs when already there), None when no recorded exits lead there."""
        if self.area is None: return None
        best, heap, done = {self.area: (0, [], self.pos)}, [(0, self.area)], set()
        while heap:
            cost, area = heapq.heappop(heap)
            if area in done: continue
            done.add(area); _, legs, entry = best[area]
            if area == goal: return cost, legs
            steps = self._search(area, start=entry)[1]
            back = [(e.to_pos, OPPOSITE[e.dir], e.area, e.pos) for e in self.exits() if e.to_area == area and e.area != area and e.dir in DELTA and e.to_pos and e.n
                    and not any(x.to_area == e.area and x.dir in DELTA for x in self.exits(area))]  # a room only ever left (entered on a scripted walk): back in from where it let out, the other way
            for at, d, to, land in [(e.pos, e.dir, e.to_area, e.to_pos) for e in self.exits(area) if e.dir in DELTA and e.failed <= e.n] + back:
                c = cost + steps.get(at, 0)
                if at in steps and (to not in best or c < best[to][0]):
                    best[to] = (c, [*legs, (area, at, d)], land); heapq.heappush(heap, (c, to))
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
            area.kind, area.looked_cells, area.label = a.get("kind"), a.get("looked_cells", 0), a.get("label")
            area.cells, area.walked = {(x, y): look for x, y, look in a["cells"]}, {tuple(w) for w in a["walked"]}
            area.carried = a.get("carried", 0)
            area.stood = Counter({(x, y): n for x, y, n in a["stood"]}) if "stood" in a else Counter({tuple(w): 1 for w in a["walked"]})  # records before `stood`: every walked cell counts once
            m.signs |= {(a["id"], (x, y)): s for x, y, s in a.get("signs", [])}
            area.names, area.votes = {(x, y): n for x, y, n in a["names"]}, {(x, y): Counter(c) for x, y, c in a["votes"]}
            area.atlas, area.cands = mode == "atlas" or a.get("atlas", False), {k: tuple(v) for k, v in a.get("cands", {}).items()}
        pos = lambda p: tuple(p) if p else None
        if mode == "restore":
            for e in doc["edges"]:
                m.edges[(e["area"], tuple(e["pos"]), e["dir"])] = Edge(e["area"], tuple(e["pos"]), e["dir"], e["step"], e["source"], Counter(e["tally"]), e["to_area"], pos(e["to_pos"]), Counter(e["asked"]), e["said"], e["failed"], e.get("opens", []), e.get("again", 0), e.get("read_at", 0), e.get("back", ""), e.get("frozen", -1), e.get("none_at", 0))
            m.left, m.area, m.pos, m.resume, m.epoch = doc["left"], doc["current"]["area"], tuple(doc["current"]["pos"]), True, doc.get("epoch", 0)
            m.anchor = {k: tuple(v) for k, v in doc.get("anchor", {}).items()}
            m.visits = [tuple(v) for v in doc.get("visits", [])]
        else:
            for e in doc["exits"]: m.edges[(e["area"], tuple(e["pos"]), e["dir"])] = Edge(e["area"], tuple(e["pos"]), e["dir"], 0, "atlas", Counter(cut=max(e.get("n", 1), 1)), e["to_area"], pos(e["to_pos"]))
            m.pending = True
        return m

    def save(self):
        """Overwrite memory/map.json (the whole map) and the viewer's tiles.jsonl and places.jsonl (rows keyed by id, as agent.memory.Memory reads them)."""
        self.folder.mkdir(parents=True, exist_ok=True)
        areas = [{"id": a.id, "name": a.name, "cells": [[x, y, look] for (x, y), look in a.cells.items()], "walked": [list(at) for at in sorted(a.walked)], "stood": [[*at, n] for at, n in a.stood.items()], "carried": a.carried,
                  "blocked": [[*e.pos, e.dir] for e in self.edges.values() if e.area == a.id and self.shut(a.id, e.pos, e.dir)], "names": [[x, y, name] for (x, y), name in a.names.items()], "signs": [[*c, s] for (x, c), s in self.signs.items() if x == a.id],
                  "caption": a.caption, "kind": a.kind, "looked_cells": a.looked_cells, "label": a.label, "votes": [[x, y, dict(c)] for (x, y), c in a.votes.items()], "atlas": a.atlas, "cands": {k: list(v) for k, v in a.cands.items()}} for a in self.areas.values()]
        doc = {"areas": areas, "exits": [{"area": e.area, "pos": e.pos, "dir": e.dir, "to_area": e.to_area, "to_pos": e.to_pos, "step": e.step, "source": e.source, "n": e.n, "tries": e.tries} for e in self.exits()], "things": [asdict(t) for a in self.areas for t in self.things(a)],
               "edges": [{"area": e.area, "pos": e.pos, "dir": e.dir, "step": e.step, "source": e.source, "tally": dict(e.tally), "to_area": e.to_area, "to_pos": e.to_pos,
                          "asked": dict(e.asked), "said": e.said, "failed": e.failed, "opens": e.opens, "again": e.again, "read_at": e.read_at, "back": e.back, "frozen": e.frozen, "none_at": e.none_at} for e in self.edges.values()],
               "visits": [list(v) for v in self.visits], "epoch": self.epoch, "left": self.left, "current": {"area": self.area, "pos": list(self.pos)}, "anchor": {k: list(v) for k, v in self.anchor.items()}}
        (self.folder / "map.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        tiles, places = [], []
        for a in self.areas.values():
            for at in a.cells:
                tiles.append({"id": f"{a.id}@{at[0]},{at[1]}", "place": a.id, "x": at[0], "y": at[1], "floor": any(self.passable(a.id, at, d) for d in DELTA),
                              "blocked": [d for d in DELTA if self.shut(a.id, at, d)]})
            regions = Counter(a.names.values()).most_common(1)
            edges = [{"to": e.to_area, "via": e.dir, "ok": e.n} for e in self.exits(a.id)]
            places.append({"id": a.id, "name": ", ".join(self.named(a.id)) or (regions[0][0] if regions else a.id), "state": "live", "edges": edges})
        (self.folder / "tiles.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in tiles), encoding="utf-8")
        (self.folder / "places.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in places), encoding="utf-8")


# ---- scoring against RAM (python -m player.map score [--corpus | RUN ...]) ----
JOINED = (0, 12, 1)  # RAM maps that join without a screen cut (D2); a run adds any other map it entered with no blank screen
DIRS = tuple(DELTA)


PAD = 1  # grey cells drawn around the place picture: never seen


def _norm(text): return re.sub(r"[^a-z0-9]", "", text.lower())


def _ratio(a, b): return round(a / b, 4) if b else None


def purity(recs, outdoor):
    """Steps off the outdoor maps: the share whose area's majority RAM map is the step's map, and the RAM maps split over several areas."""
    inside = [r for r in recs if r["map"] not in outdoor]
    by, maps = {}, {}
    for r in inside: by.setdefault(r["area"], Counter())[r["map"]] += 1; maps.setdefault(r["map"], set()).add(r["area"])
    major = {a: c.most_common(1)[0][0] for a, c in by.items()}
    return {"n": len(inside), "purity": _ratio(sum(major[r["area"]] == r["map"] for r in inside), len(inside)),
            "split_maps": {m: len(a) for m, a in maps.items() if len(a) > 1}}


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
    recs, joined, seen_maps, count = [], set(), set(), Counter()
    exits, crossed, crossed_exit = Counter(), set(), set()
    with tempfile.TemporaryDirectory() as tmp:
        looks = LookTable(corpus.RUNS / "looks" / "pokemon_red.v2.jsonl", "v2_s4_" + run)
        mp = Map(tmp, looks)
        for row in rows:
            count[row["window"]] += 1; count["presses"] += 1; count["resync"] += row["resync"]
            step, key, got, a, b = row["step"], row["key"], row["got"], row["a"], row["b"]
            if row["first"]: mp.lost(mk(row["first"]), step) if mp.area else mp.see(mk(row["first"]), step)
            view = mk(row["view"])
            mp.moved(key, got or "event", view, step)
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
            recs.append({"step": step, "area": mp.area, "pos": mp.pos, "map": b["map"], "xy": (b["x"], b["y"])})
    outdoor = set(JOINED) | joined
    result = {"presses": {k: count[k] for k in ("presses", "faithful", "diverged", "resync")}, "scored_steps": len(recs), "outdoor_maps": sorted(outdoor),
              "purity": purity(recs, outdoor), "drift": drift(recs),
              "outdoor_all_steps_purity": {"by_area": outdoor_purity(recs, outdoor, lambda r: r["area"])},
              "exits": {**{k: exits[k] for k in ("crossings", "recorded", "on_warp", "warp_known", "return_trips", "identified", "identified_right")},
                        "precision": _ratio(exits["on_warp"], exits["recorded"]), "recall": _ratio(len(crossed_exit), len(crossed))}}
    try: result["m1_purity"] = json.loads(Path(".tmp/audit", run + ".json").read_text(encoding="utf-8"))["M1"]["purity"]
    except (OSError, KeyError, ValueError): result["m1_purity"] = None
    return run, result


def passes(result):
    p = result["purity"]["purity"]
    return {"purity": p is None or p >= .95, "drift": result["drift"]["events"] == 0}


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
