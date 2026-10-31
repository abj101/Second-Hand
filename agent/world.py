"""Spatial state and bookkeeping for the act path."""
import hashlib, json, re
import unicodedata
from collections import Counter
from dataclasses import replace
from itertools import pairwise
from PIL import Image, ImageDraw
from numpy import ndarray
from agent.memory import ACTOR_KINDS, STATIC_GATE, TRANSIENT, _actor, _base, _distance, _is_exit as _memory_is_exit, VIEW_MATCH, _nameable, _stored, _view_score, normalize_kind, place_aliases, place_name
from agent.observer import changed, cut
from agent.space import DIRS, ENCOUNTER_COST, EXIT_COST, UNKNOWN_COST, _carried, _outcomes, _refuses, _route_context, exit_to, fold, frontier, mark_exit, outward, push_dirs, push_failed, route, route_refuses, tile_of
from agent.skills import SkillResult, approach, on_player, press
from agent.track import Tracker

TRAVEL_MAX_INPUTS, BUMPS = 120, 3
MISS_TO_STALE, ACTOR_STALE_STEPS = 2, 20
LANDMARKS_PER_PLACE, MAP_W, MAP_H, VIEW_TOKENS = 8, 21, 15, 500
_DROP = object()

def _spot_name(value): return re.sub(r"\W+", " ", unicodedata.normalize("NFKC", str(value or "")).casefold(), flags=re.UNICODE).strip()

def _checkpoint(value):
    if isinstance(value, (Image.Image, ndarray)): return _DROP
    if isinstance(value, dict): return {k: clean for k, v in value.items() if k not in {"arrival", "frame"} and (clean := _checkpoint(v)) is not _DROP}
    if isinstance(value, (list, tuple)): return [clean for v in value if (clean := _checkpoint(v)) is not _DROP]
    return value
def _fate(segments, fate):  # live-run odometer log: what became of each drained segment
    for segment in segments:
        for log in segment.get("_logs", [segment.setdefault("_log", {})]): log["fate"] = fate
def _log_count(segments): return sum(len(segment.get("_logs", ())) or 1 for segment in segments)

TYPING = {"keyboard", "input_field"}  # a text field on a modal screen: type
FURNITURE = {"player", "dialogue_box", "text", "logo", "cursor"}  # screen chrome: never a choice on a modal screen

def modal(per):
    return per.get("screen") != "world" or any(normalize_kind(e.get("kind")) in {"dialogue_box", "menu", "keyboard", "input_field"} for e in per.get("entities", []))

def fail_key(place, verb, target, inputs=(), ref=None):
    """Intent key "place|family|subject", the one key Loop.fails, the option notes and the trace share. Presses: family buttons, direction keys
    collapse (else the first button). Other actions: family approach for walking (approach, go_to, explore), else the verb (interact, select,
    advance, cancel, type). Subject: ref, the entity, exit or place the action resolved to (never a label), else the target's name."""
    if verb == "buttons":
        t, keys = str(target).split(), set(inputs)
        if t and all(x.upper() in keys for x in t): u = list(dict.fromkeys(x.upper() for x in t)); t = [x for x in u if x in DIRS] or u[:1]
        return f"{place}|buttons|{' '.join(t).casefold() or verb}"
    family = "approach" if verb in ("approach", "go_to", "explore", "") else verb
    return f"{place}|{family}|{ref or str(target).casefold() or verb}"
def exit_ref(x):
    tiles = sorted(tuple(d["tile"]) for d in x["doors"])
    tile = tiles[0] if tiles else x.get("tile")
    if tile: return f"exit:{tile[0]},{tile[1]}"
    if x.get("ident"): return f"thing:{x['ident']}"
    return x.get("name")

def _yx(pos, name):  # sort key: row, column, name; no position sorts last
    return (pos[1], pos[0], str(name or "")) if isinstance(pos, (list, tuple)) and len(pos) == 2 else (10**6, 10**6, str(name or ""))

def _away(pos, tile):
    dx, dy = tile[0] - pos[0], tile[1] - pos[1]
    parts = ([f"{abs(dx)} {'left' if dx < 0 else 'right'}"] if dx else []) + ([f"{abs(dy)} {'up' if dy < 0 else 'down'}"] if dy else [])
    return ", ".join(parts) or "here"

def _is_exit(e):
    return any(normalize_kind(k) == "exit" for k in (e.get("kind"), *e.get("kinds", []))) or any(
        str(n).casefold().startswith("exit:") for n in (e.get("name"), *e.get("aliases", [])))

def _beyond_suffix(far):  # far: one exit's {"unused_exits","unexplored"} from World.beyond, or None; " (1 unexplored exit, 10 unexplored spots beyond)" or ""
    far = far or {}
    parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((far.get("unused_exits", 0), "unexplored exit"), (far.get("unexplored", 0), "unexplored spot")) if n]
    return f" ({', '.join(parts)} beyond)" if parts else ""

def _cross_key(place, tile, other):  # one 'crossings' row per exit tile and the place on its other side
    return f"{place}@{tile[0]},{tile[1]}>{other}"

def unseen_edges(mem, pid):  # untried edges of pid whose target cell is not in its seen store: "unexplored"
    seen = set((mem.get("seen", pid) or {}).get("cells", []))
    return [(t, d) for t, d in frontier(mem, pid) if f"{t[0] + DIRS[d][0]},{t[1] + DIRS[d][1]}" not in seen]

def open_cells(mem, pid):  # cells just past a screen edge that showed something (not uniform void), not seen since: the place may go on there
    row = mem.get("seen", pid) or {}
    return set(row.get("open", [])) - set(row.get("cells", []))

def unexplored(mem, pid):
    row = mem.get("seen", pid) or {}
    seen, cells = set(row.get("cells", [])), set(row.get("open", [])) & set(row.get("cells", []))
    seen_cells = {tuple(map(int, cell.split(","))) for cell in cells}
    tiles = [r for r in mem.rows("tiles") if r.get("place") == pid]
    known = {(r["x"], r["y"]) for r in tiles} | {
        (r["x"] + DIRS[d][0], r["y"] + DIRS[d][1]) for r in tiles for d in r.get("blocked", []) if d in DIRS}
    edge = {c for c in seen_cells if c not in known and any(f"{c[0]+dx},{c[1]+dy}" not in seen for dx, dy in DIRS.values())}  # edge cells may be walls; each costs at most one bump before `known` excludes it.
    return {tuple(map(int, cell.split(","))) for cell in open_cells(mem, pid)} | {
        (tile[0] + DIRS[d][0], tile[1] + DIRS[d][1]) for tile, d in unseen_edges(mem, pid)} | edge

def frontier_cells(mem, pid):
    """unexplored() plus the rim of the seen area: a seen, never-walked cell beside unseen ground. unexplored() only keeps
    seen cells that were once past a screen edge, so ground seen directly on screen (the far end of a corridor) never counted."""
    row = mem.get("seen", pid) or {}; seen = set(row.get("cells", []))
    tiles = [r for r in mem.rows("tiles") if r.get("place") == pid]
    known = {(r["x"], r["y"]) for r in tiles} | {(r["x"] + DIRS[d][0], r["y"] + DIRS[d][1]) for r in tiles for d in r.get("blocked", []) if d in DIRS}
    store = getattr(mem, "looks", None)
    def walkable(c):  # the movement model has walked onto this look more than it was blocked: ground, not a wall, tree or room edge
        look = mem.get("looks", f"{pid}@{c[0]},{c[1]}")
        if not (look and store and hasattr(store, "outcomes")): return False
        counts = [store.outcomes(look["look"], d) for d in DIRS]
        went = sum(n for c_ in counts for o, n in c_.items() if o == "moved" or o.startswith("carried:")); stopped = sum(c_.get("blocked", 0) for c_ in counts)
        return went >= 2 and went > stopped
    # a look never walked on stays out of the rim; unknown ground beyond it still shows through unexplored().
    rim = {c for c in (tuple(map(int, s.split(","))) for s in seen) if c not in known and any(f"{c[0]+dx},{c[1]+dy}" not in seen for dx, dy in DIRS.values()) and walkable(c)}
    return unexplored(mem, pid) | rim

def _side_regions(cells, walked):  # a rim can wrap the seen area: a region reaching opposite sides is split by side, so each edge is its own frontier
    out = []
    for region in _regions(cells):
        sides = {}
        for c in region: sides.setdefault(_frontier_side({c}, walked), set()).add(c)
        ring = {"north edge", "south edge"} <= sides.keys() or {"east edge", "west edge"} <= sides.keys()
        out += [part for side in sorted(sides) for part in _regions(sides[side])] if ring else [region]
    return out

def _regions(cells):
    todo, out = set(cells), []
    while todo:
        seed = min(todo); todo.remove(seed); region, stack = {seed}, [seed]
        while stack:
            x, y = stack.pop()
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    p = x + dx, y + dy
                    if (dx or dy) and p in todo: todo.remove(p); region.add(p); stack.append(p)
        out.append(region)
    return out

def _frontier_name(row): return f"{row['side']} {row['letter']} ({row['size']} unseen)"
def _frontier_letter(index): return f"F{index + 1}"  # its own label space: map letters A, B, ... name things, so "B" never means a frontier
def _anchor_letter(tile):
    x, y = (2 * value if value >= 0 else -2 * value - 1 for value in tile)
    total = x + y
    return _frontier_letter(total * (total + 1) // 2 + y)
def _centroid(cells):
    return tuple(sum(p[i] for p in cells) / len(cells) for i in (0, 1))
def _frontier_side(region, walked):
    cx, cy = _centroid(region); lx, hx = min(x for x, _ in walked), max(x for x, _ in walked); ly, hy = min(y for _, y in walked), max(y for _, y in walked)
    amount, side = max(((ly-cy, "north edge"), (cy-hy, "south edge"), (cx-hx, "east edge"), (lx-cx, "west edge")))
    return side if amount > 0 else "inner gap"

def _approaches(walked, region, side, reach=6):
    """(walled, tried): along the region's span, the outermost walked tile of each row/column on its side, and how many of
    those have a blocked side facing it. A frontier behind a wall line looks like open ground but cannot be reached that way."""
    way, axis = {"north edge": ("UP", 0), "south edge": ("DOWN", 0), "east edge": ("RIGHT", 1), "west edge": ("LEFT", 1)}.get(side, (None, None))
    if way is None: return 0, 0
    sign = 1 if way in ("RIGHT", "DOWN") else -1
    near = {}  # row/column -> depths of region cells along the side
    for p in region: near.setdefault(p[axis], []).append(p[1 - axis] * sign)
    outer = {}
    for (x, y), row in walked.items():
        key, depth = (x, y)[axis], (x, y)[1 - axis] * sign
        if key in near and (key not in outer or depth > outer[key][0]): outer[key] = (depth, row)
    facing = [row for key, (depth, row) in outer.items() if any(0 < d - depth <= reach for d in near[key])]  # the frontier lies within reach (about half a screen) past this tile
    return sum(way in row.get("blocked", []) for row in facing), len(facing)

def _direction(pos, target):
    dx, dy = target[0] - pos[0], target[1] - pos[1]
    if not dx and not dy: return None
    return ("RIGHT" if dx > 0 else "LEFT") if abs(dx) >= abs(dy) else ("DOWN" if dy > 0 else "UP")

def _open_edge(frame, t):
    """{side: [i, ...]}: the edge tiles (i-th along that side) that show something, not uniform void, so the place may continue past them.
    <=2 grey levels in a tile = void (Game Boy black/white borders); a game with textured void needs a better test"""
    g = frame.convert("L"); w, h = g.size; cols, rows = w // t, h // t
    drawn = lambda x, y: g.crop((x * t, y * t, x * t + t, y * t + t)).getcolors(2) is None  # None = more than 2 levels
    return {"LEFT": [y for y in range(rows) if drawn(0, y)], "RIGHT": [y for y in range(rows) if drawn(cols - 1, y)],
            "UP": [x for x in range(cols) if drawn(x, 0)], "DOWN": [x for x in range(cols) if drawn(x, rows - 1)]}

class World:
    _travel_open = False
    size = None
    def __init__(self, mem, tile_px):
        self.mem, self.tile_px = mem, tile_px
        self.tracker = Tracker(tile_px or 16)  # pixel tracks keep one id per moving thing; Loop wraps the env so it sees every frame
        self.odometer = self.tracker.odometer; self.odometer.tile_px = tile_px; self._odo_px = (0, 0); self._odo_stats = None
        self._odo_screen = None
        self._held = None
        self._silent = []
        self.pos, self.drift, self.drift_ref = (0, 0), None, None
        self.entity_tiles, self.entity_ids, self.actor_tiles = {}, {}, frozenset()
        self.entities, self.pa, self._prepared = [], None, None; self._prepared_segments, self._prepared_forced, self._prepared_scene_cut = [], False, False
        self.legend, self.legend_place = {}, None
        self._observed_per = None
        self.novel = 0
        self.current_place = None
        self.region = None
        self.unsettled, self.no_response = False, 0
        self._travelled = None
        self._last_miss_hash, self._last_actor_miss_hash = {}, {}
        self.self_spot, self._self_contradictions, self._self_from_motion = None, 0, False
        self._hud, self._persist = {}, {}
    def _anchor(self, per, size):
        return next((e.get("at") for e in per.get("entities", [])
                     if e.get("kind", "").casefold() == "player"), None)
    def _self_index(self, per, size):
        entities = per.get("entities", [])
        valid = lambda e: isinstance(e.get("at"), list) and len(e["at"]) == 2
        if self._self_from_motion and self.self_spot is not None and self.tile_px:
            near = [(max(abs(e["at"][i] - self.self_spot[i]) * size[i] for i in (0, 1)), n)
                    for n, e in enumerate(entities) if valid(e)]
            return min(near)[1] if near and min(near)[0] <= self.tile_px / 2 else None
        return next((i for i, e in enumerate(entities) if e.get("kind", "").casefold() == "player"), None)
    def _observation(self, per, size):
        self_i = self._self_index(per, size)
        return {**per, "entities": [{"name": ""} if i == self_i else e for i, e in enumerate(per.get("entities", []))]}
    def _tiles(self, per, anchor, size, place):
        if per.get("screen") != "world" or (self.mem.get("places", place) or {}).get("screen") != "world" or place == self.mem.unplaced: return {}  # a title or menu screen before any map has no world tiles: its things keep text identity
        entities = per.get("entities", [])
        self_i = self._self_index(per, size)
        valid = lambda e: isinstance(e.get("at"), list) and len(e["at"]) == 2
        if not anchor or not self.tile_px: return {}
        return {i: tile_of(e["at"], anchor, self.pos, size, self.tile_px)
                for i, e in enumerate(entities) if i != self_i and valid(e)}
    def fix_player(self, per, size):
        if per.get("screen") != "world" or not self.tile_px or not self._self_from_motion or self.self_spot is None: return None
        entities = per.get("entities", [])
        players = [e for e in entities if e.get("kind", "").casefold() == "player"]
        old = list(players[0]["at"]) if players and isinstance(players[0].get("at"), list) else None
        original = [(e, e.get("kind"), e.get("name")) for e in entities]
        median = self.self_spot
        dist = lambda at: max(abs(at[i] - median[i]) * size[i] for i in (0, 1))
        valid_at = lambda e: isinstance(e.get("at"), list) and len(e["at"]) == 2
        player = next((e for e in players if valid_at(e) and dist(e["at"]) <= 1.5 * self.tile_px), None)
        if player:
            fixed = list(player["at"])
        else:
            candidates = [(dist(e["at"]), e) for e in entities if valid_at(e)]
            near = min(candidates, key=lambda item: item[0]) if candidates else None
            if near and near[0] <= self.tile_px / 2:
                player = near[1]
                fixed = list(player["at"])
            else:
                player = {"kind": "player", "name": "player", "at": list(median)}
                entities.append(player)
                fixed = list(median)
        for e in players:
            if e is not player:
                e["kind"] = "character"
                if e.get("name") == "player": e["name"] = "character"
        player["kind"], player["name"] = "player", "player"
        changed = not players or any(e.get("kind") != kind or e.get("name") != name for e, kind, name in original)
        return {"from": old, "to": fixed} if changed else None
    def mark(self, frame, screen_was_world):
        if not self._self_from_motion or self.self_spot is None or not screen_was_world: return frame, False
        image = frame.copy()
        x, y = self.self_spot[0] * frame.width, self.self_spot[1] * frame.height
        # fixed red outline and offsets from the 2026-10-13 test; pick a contrasting colour per frame if a colour game hides it.
        ImageDraw.Draw(image).rectangle([x - 9, y - 10, x + 9, y + 9], outline="red", width=1)
        return image, True
    def before(self, per, place, prior, size, step, frame=None):
        self.current_place, self.size = place, size
        self._odo_screen = per
        silent, self._silent = self._silent, []
        if per.get("screen") == "world":
            for entry in silent:
                if entry["place"] != self.mem.unplaced:
                    fold(self.mem, entry["place"], tuple(entry["tile"]), [{"dir": entry["dir"], "shift": None, "no_response": True}], self.tile_px, entry["step"], actors=frozenset(map(tuple, entry["actors"])))
        if per.get("screen") == "world": self.name(place, per.get("place"), step)
        if prior and place != prior:
            held = self._held
            if held and held["src"] == prior:
                located = self._locate(place, frame)
                delta = tuple(round(-sum(move[i + 1] for seg in held["segments"] for move in seg.get("moves", [])) / self.tile_px) for i in (0, 1)) if self.tile_px else (0, 0)
                arrival = tuple(located[i] - delta[i] for i in (0, 1)); self.pos = arrival; self._odo_px = (0, 0)
                self._held = None
                for segment in held["segments"]: self._odometer_fold({**segment, "_place": place}, place, step)
                if held["dir"]:
                    mark_exit(self.mem, held["src"], held["tile"], held["dir"], place, arrival, step)
                    self._cross(held["src"], held["tile"], place, arrival, step)
            else:
                if held:
                    self._held = None
                    if self._odo_stats is None: self.odometer_begin()
                    self._odo_stats["dropped"] += _log_count(held["segments"]); self._settle(held["segments"], "dropped")
                self.pos, self._odo_px = self._locate(place, frame), (0, 0)
            self.drift = self.drift_ref = None
            self._observed_per = None; self.tracker.clear()
        elif self._held and per.get("screen") == "world" and place == self._held["src"]:
            held = self._held; self._held = None
            for segment in held["segments"]: self._odometer_fold(segment, held["src"], step)
        player = next((e for e in per.get("entities", []) if e.get("kind", "").casefold() == "player"), None)
        pa = self.self_spot if self._self_from_motion else self._anchor(per, size) if player else None
        self.pa = pa
        self.tracker.phase = (round(pa[0] * size[0]) % self.tile_px, round(pa[1] * size[1]) % self.tile_px) if pa and self._self_from_motion and self.tile_px else None  # sprites rest on the player's grid
        px, py = (pa[0] * size[0], pa[1] * size[1]) if pa else (0, 0); self.tracker.ignore = [(max(0, int(px) - 10), max(0, int(py) - 10), int(px) + 10, int(py) + 10)] if pa else []  # the player animates in place: not a thing that moved
        proj = lambda at: tile_of(at, pa, self.pos, size, self.tile_px) if pa and self.tile_px and isinstance(at, list) and len(at) == 2 else None
        tiles = self._tiles(per, pa, size, place)
        observed = self._observation(per, size)
        reused = per is self._observed_per
        ids = {} if per.get("screen") != "world" else self.entity_ids if reused else self.mem.observe(observed, place, step, tiles, self._hits(observed))
        self._observed_per = per; self._follow(per, ids, pa, size, frame, reused, step)
        if (per.get("screen") == "world" and not per.get("text")
                and not any(e.get("kind") == "dialogue_box" for e in per.get("entities", []))
                and pa and self.tile_px and place):
            matched = set(ids.values())
            for row in self.mem.rows("entities"):
                if (row.get("place") == place and row.get("tile") and tuple(row["tile"]) == tuple(self.pos)
                        and row["id"] not in matched and row.get("state") != "merged" and _actor(row)
                        and (row.get("status") != "gone" or not str(row.get("note", "")).startswith("left: step "))):
                    self.mem.upsert("entities", {**row, "status": "gone", "note": f"left: step {step}"})
        held = {tuple(r["tile"]) for r in self.mem.rows("entities") if r.get("place") == place and r.get("status") not in ("gone", "stale") and self._actor(r["id"], r) and r.get("tile") and step - r.get("last", step) <= ACTOR_STALE_STEPS}  # silent walkaways hold a tile for two misses; a wall there is skipped until then
        self.actor_tiles = frozenset(held | {tiles[i] for i, e in enumerate(per.get("entities", [])) if i in tiles and (self._actor(ids.get(i), e) or self._self_from_motion and i != self._self_index(per, size) and e.get("kind", "").casefold() == "player")})
        self.entity_ids = ids
        if per.get("screen") == "world": self.entity_tiles = {ids[i]: p for i, p in tiles.items() if i in ids}
        self.entities = [{"id": ids.get(i), "name": e.get("name"), "kind": e.get("kind"), "at": e.get("at")}
                         for i, e in enumerate(per.get("entities", []))]
        if per.get("screen") == "world": self._tiers(per, place, ids)
        if per.get("screen") == "world" and place and self.tile_px: self.frontiers(place, step)  # also when reused: observe_after takes the perception without refreshing frontiers (~10 ms)
        return proj, tiles, ids
    def _hits(self, per):  # entity index -> id of the live pixel track under it (within a tile)
        if not self.tile_px or self.tracker.arr is None: return {}
        h, w = self.tracker.arr.shape[:2]
        tracks = {i: t for i, t in self.tracker.tracks.items() if t["status"] == "live"}
        pairs = []
        for i, e in enumerate(per.get("entities", [])):
            if isinstance(e.get("at"), list) and len(e["at"]) == 2:
                x, y = self.tracker._snap(e["at"][0] * w, e["at"][1] * h)
                pairs.extend((max(abs(t["x"] - x), abs(t["y"] - y)), i, ident)
                             for ident, t in tracks.items())
        hits, used = {}, set()
        for d, i, ident in sorted(pairs):
            if d <= self.tile_px and i not in hits and ident not in used:
                hits[i] = ident; used.add(ident)
        return hits
    def _follow(self, per, ids, anchor=None, size=None, frame=None, reused=False, step=0):  # pixel loss is evidence that an actor left
        self.tracker.seed([(ids[i], e["at"], self._actor(ids[i], e)) for i, e in enumerate(per.get("entities", []))
                           if i in ids and self._actor(ids[i], e) and e.get("kind", "").casefold() != "player" and isinstance(e.get("at"), list) and len(e["at"]) == 2])
        if per.get("screen") != "world" or per.get("text") or any(e.get("kind") == "dialogue_box" for e in per.get("entities", [])): return
        gone = self.tracker.gone() - set(ids.values())
        for ident in gone: self.tracker.tracks.pop(ident)
        for ident in gone:
            row = self.mem.get("entities", ident)
            if row and row.get("status") != "gone": self.mem.upsert("entities", {**row, "status": "gone"})
        rect = self._view_rect(anchor, size) if size else None
        if rect and frame is not None and per.get("screen") == "world" and not modal(per) and not reused:
            digest = hashlib.sha256(frame.tobytes()).hexdigest(); distinct = self._last_actor_miss_hash.get(self.current_place) != digest
            if distinct: self._last_actor_miss_hash[self.current_place] = digest
            if distinct:
                x0, y0, x1, y1 = rect
                for row in self.mem.rows("entities"):
                    if row.get("place") != self.current_place or row.get("state") == "merged" or row.get("status") in ("gone", "stale") or row["id"] in ids.values() or not self._actor(row["id"], row) or not row.get("tile"): continue
                    x, y = row["tile"]
                    if x0 + 1 <= x <= x1 - 1 and y0 + 1 <= y <= y1 - 1:
                        misses = row.get("misses", 0) + 1; status = "gone" if misses >= MISS_TO_STALE else row.get("status", "remembered")
                        self.mem.upsert("entities", {**row, "misses": misses, "status": status})
    def _promote(self, ids):
        for ident in ids:
            row = self.mem.get("entities", ident)
            if row and row.get("place") and (self.mem.get("places", row["place"]) or {}).get("state") == "merged": continue
            is_exit = bool(row and _is_exit(row))
            if is_exit and row.get("place") and self._refuted(row["place"], row.get("tile")) > 0:
                if row.get("tier") != "landmark": self.mem.upsert("entities", {**row, "tier": "landmark"})
            elif row and row.get("tier") != "interest": self.mem.upsert("entities", {**row, "tier": "interest"})
    def _actor(self, ident, entity):
        row = self.mem.get("entities", ident) if ident else None
        anchor = row.get("anchor") if row else None
        if anchor in ("actor", "world", "self", "screen"): return anchor == "actor"
        if row and row.get("kind"): return normalize_kind(row["kind"]) in ACTOR_KINDS
        return normalize_kind(entity.get("kind")) in ACTOR_KINDS
    def _tiers(self, per, place, ids):
        record = self.mem.get("places", place)
        if not record or record.get("state") == "merged": return
        for row in self.mem.rows("entities"):
            if row.get("place") == place and ("tier" not in row or "status" not in row or "misses" not in row):
                kind = normalize_kind(row.get("kind"))
                tier = "interest" if kind in ACTOR_KINDS else "transient" if kind in TRANSIENT else "landmark"
                self.mem.upsert("entities", {**row, "tier": row.get("tier", tier),
                                               "status": row.get("status", "remembered"), "misses": row.get("misses", 0)})
        text = " ".join(map(str, per.get("text", []))).casefold()
        promote = set()
        for i, entity in enumerate(per.get("entities", [])):
            ident = ids.get(i); row = self.mem.get("entities", ident) if ident else None
            if not row or row.get("place") not in (place, None): continue
            kind, name = normalize_kind(entity.get("kind")), str(entity.get("name", "")).casefold()
            is_exit = _is_exit(entity) or _is_exit(row)
            failed_exit = is_exit and self._refuted(place, row.get("tile")) > 0
            named = bool(name and name in text)
            tier = "interest" if row.get("tier") == "interest" else "transient" if kind in TRANSIENT else row.get("tier") or "landmark"
            if failed_exit: tier = "landmark"
            elif self._actor(ident, entity) or is_exit or named: tier = "interest"
            if tier != row.get("tier"): self.mem.upsert("entities", {**row, "tier": tier})
        promote.update(r["id"] for r in self.mem.rows("entities")
                       if r.get("place") == place and r.get("name") and str(r["name"]).casefold() in text)
        promote.update(r.get("s") for r in self.mem.rows("relations")
                       if r.get("src") == "observed" and r.get("sup", 0) and r.get("s"))
        self._promote(i for i in promote if self.mem.get("entities", i) and self.mem.get("entities", i).get("place") == place)
    def _refuted(self, place, tile):
        if tile is None: return 0
        x, y = tile
        if any(r["id"].startswith(f"{place}@{x},{y}>") for r in self.mem.rows("crossings")): return 0
        blocked = 0
        for direction, (dx, dy) in DIRS.items():
            neighbour = self.mem.get("tiles", f"{place}@{x - dx},{y - dy}")
            if neighbour and neighbour.get("floor") is True and direction in neighbour.get("blocked", []): blocked += 1
        here = self.mem.get("tiles", f"{place}@{x},{y}")
        if here and here.get("floor") is True and not push_dirs(self.mem, place, tile): blocked += 1
        return blocked
    def _exit_reason(self, place, tile, placement=None):
        if tile is None: return ""
        x, y = tile
        reach = self.mem.get("reach", f"{place}@{x},{y}") or {}
        if reach.get("n", 0) >= 2: return f"not reached {reach['n']}×"
        direction = outward(self.mem, place, tile, placement); dx, dy = DIRS[direction]
        # known floor only; no reachability inference beyond an exit.
        if any(r.get("place") == place and r.get("floor") is True and
               (r["y"] == y if dx else r["x"] == x) and
               (r["x"] - x) * dx + (r["y"] - y) * dy > 0 for r in self.mem.rows("tiles")):
            return "ground continues beyond it"
        blocked = self._refuted(place, tile)
        return f"walked into {blocked}×" if blocked else ""
    def _notes(self, ident):
        """Evidence shown after a remembered thing: refuted 'does_nothing' (walked into it) and repeated text."""
        out = []
        for r in self.mem.rows("relations"):
            if r.get("s") != ident: continue
            if r.get("p") == "does_nothing" and r.get("state") == "refuted" and r.get("ev"): out.append(f"not working: walked into {r.get('con', 0)}×, steps {min(r['ev'])}–{max(r['ev'])}")
            elif r.get("p") == "says" and r.get("why"): out.append(r["why"])
        said = [row.get("key") for row in getattr(self, "view_texts", []) if row.get("who") == f"thing:{ident}" and row.get("key")]
        if said: out.append(f"said: {', '.join(said[-2:])}")
        row = self.mem.get("entities", ident) or {}; tile = row.get("tile")
        ground = self.mem.get("tiles", f"{row.get('place')}@{tile[0]},{tile[1]}") if _is_exit(row) and tile else None
        if ground and ground.get("floor") is True and not ground.get("exit"): out.append("walked over, no way out here yet")  # a path the model called an exit; a warp needing a push still shows, only noted
        return "".join(f"; {n}" for n in out)
    def _view_rect(self, anchor, size):
        if not anchor or not self.tile_px: return None
        width, height = size[0] // self.tile_px, size[1] // self.tile_px
        if not width or not height: return None
        ax, ay = (round(anchor[i] * size[i] / self.tile_px - .5) for i in (0, 1))
        x0, y0 = self.pos[0] - ax, self.pos[1] - ay
        return (x0, y0, x0 + width - 1, y0 + height - 1)
    def _record_view(self, per, frame, reused, place, size, step, anchor, ids):
        self.novel = 0
        if self.unsettled:
            self._observed_per = None
            return
        if per.get("screen") != "world": return
        live = {r["id"] for r in self.mem.rows("places") if r.get("state") != "merged"}
        rect = self._view_rect(anchor, size) if place in live and place != self.mem.unplaced else None
        world_screen = per.get("screen") == "world"
        modal_screen = modal(per)
        if rect and world_screen:
            x0, y0, x1, y1 = rect
            seen = self.mem.get("seen", place) or {"id": place, "cells": [], "step": step}
            cells = set(seen.get("cells", [])); added = {f"{x},{y}" for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)} - cells
            self.novel = len(added)
            past = {"LEFT": lambda i: (x0 - 1, y0 + i), "RIGHT": lambda i: (x1 + 1, y0 + i), "UP": lambda i: (x0 + i, y0 - 1), "DOWN": lambda i: (x0 + i, y1 + 1)}
            edge = _open_edge(frame, self.tile_px) if frame is not None and not modal_screen else {}
            was = set(seen.get("open", [])); opened = {"%d,%d" % past[d](i) for d, idx in edge.items() for i in idx} - was
            if added or opened: self.mem.upsert("seen", {"id": place, "cells": sorted(cells | added), "open": sorted(was | opened), "step": step})
        distinct = False
        if rect and world_screen and not modal_screen and not reused:
            digest = hashlib.sha256(frame.tobytes()).hexdigest()
            distinct = self._last_miss_hash.get(place) != digest
            if distinct: self._last_miss_hash[place] = digest
        if rect:
            x0, y0, x1, y1 = rect
            mx0, my0, mx1, my1 = x0 + 1, y0 + 1, x1 - 1, y1 - 1
            if self.mem.looks is not None and frame is not None and world_screen and not modal_screen and self.tile_px:
                # assumes the pixel grid starts at (0,0) when settled; V0 matched all 1,083 frames, but scrolling-phase games need tracker phase.
                gray, t = frame.convert("L"), self.tile_px; checked, changed = 0, []
                for x in range(x0, x1 + 1):
                    for y in range(y0, y1 + 1):
                        if (x, y) == tuple(self.pos) or (x, y) in self.actor_tiles: continue
                        ident = f"{place}@{x},{y}"; look = hashlib.blake2b(gray.crop(((x - x0) * t, (y - y0) * t, (x - x0 + 1) * t, (y - y0 + 1) * t)).tobytes(), digest_size=8).hexdigest()
                        old = self.mem.get("looks", ident); checked += 1
                        if old and old.get("look") != look: changed.append((old["look"], look, (x, y)))
                        if not old or old.get("look") != look: self.mem.upsert("looks", {"id": ident, "place": place, "x": x, "y": y, "look": look, "step": step})
                if hasattr(self.mem.looks, "link") and 2 * len(changed) < checked:  # a few cells changed in place: animation; most changed: a shifted grid or the wrong place
                    for a, b, cell in changed: self.mem.looks.link(a, b, place, cell, step)
        matched = set(ids.values()) if place in live else set()
        for row in self.mem.rows("entities"):
            if row.get("place") not in live: continue
            ident, old_status = row["id"], row.get("status", "remembered")
            status = old_status
            tier = row.get("tier", "landmark")
            is_matched = row.get("place") == place and ident in matched
            if is_matched or status == "gone" or row.get("src") == "map" or row.get("kind") == "spot": continue  # map handles and named spots do not age from picture misses
            if status == "seen": row = {**row, "status": "remembered"}; status = "remembered"
            if self._actor(ident, row):
                if step - row.get("last", step) >= ACTOR_STALE_STEPS and status != "stale":
                    self.mem.upsert("entities", {**row, "status": "stale"})
                elif old_status != status: self.mem.upsert("entities", row)
                continue
            if (row.get("place") == place and distinct and tier in ("interest", "landmark") and row.get("tile") and
                    mx0 <= row["tile"][0] <= mx1 and my0 <= row["tile"][1] <= my1):
                misses = row.get("misses", 0) + 1
                status = "stale" if misses >= MISS_TO_STALE else status
                row = {**row, "misses": misses, "status": status}
            if row.get("status") != self.mem.get("entities", ident).get("status") or row.get("misses") != self.mem.get("entities", ident).get("misses"):
                self.mem.upsert("entities", row)
    def odometer_begin(self):
        with self.odometer.lock: self.odometer.cost_ms = 0.0
        self._odo_stats = {"frames": 0, "px": [0, 0], "uncertain": 0, "cuts": 0, "gap": False, "dropped": 0, "absorbed": 0, "drained": False, "segments": []}
    def odometer_trace(self): return {**{k: v for k, v in (self._odo_stats or {}).items() if k not in ("drained", "segments")}, "cost_ms": self.odometer.cost_ms} if self._odo_stats and self._odo_stats["drained"] else None
    def odometer_segments(self): return self._odo_stats["segments"] if self._odo_stats and self._odo_stats["drained"] else None  # per-segment log, kept off odometer_trace so golden trace rows stay unchanged
    def _odometer_drain(self, through, place, step, bumps=(), next_per=None, next_place=None):
        segments = self.odometer.take(through=through)
        bumps = list(bumps)
        if self._odo_stats is None: self.odometer_begin()
        stats = self._odo_stats; stats["drained"] |= any(not seg.get("_synthetic") for seg in segments)
        screen, screen_place, cut = self._odo_screen or next_per, place, False
        for segment in segments:
            if cut: screen, screen_place = next_per or screen, next_place or place
            segment["_screen"], segment["_place"] = screen, screen_place
            stats["frames"] += segment["frames"]; stats["uncertain"] += segment["uncertain"]
            stats["cuts"] += segment["cut"] is not None; stats["gap"] |= segment["gap"]
            stats["px"] = [stats["px"][i] + sum(move[i + 1] for move in segment["moves"]) for i in (0, 1)]
            cut |= segment.get("cut") is not None or segment.get("gap", False)
        for bump_index, move in enumerate(bumps):
            raw = move
            if isinstance(move, (tuple, list)) and len(move) == 2: move = {"dir": move[0], "shift": move[1]}
            if not isinstance(move, dict): continue
            at = move.get("at") if move.get("at") is not None else through if through is not None else self.odometer.seq
            if isinstance(raw, dict): raw.setdefault("at", at)
            move = raw if isinstance(raw, dict) else dict(move, at=at)
            i = next((i for i, seg in enumerate(segments) if seg["end"] is not None and at is not None and at <= seg["end"]), len(segments) - 1)
            bump = move.get("shift") in ((0, 0), 0) or move.get("no_response") and move.get("shift") is None
            if not bump:
                if at is not None and i >= 0: segments[i].setdefault("_presses", []).append(move)
                continue
            if i < 0:
                segments.append({"start": None, "end": None, "moves": [], "cut": None, "gap": False, "arrival": None, "frames": 0, "uncertain": 0, "_synthetic": True, "_screen": self._odo_screen, "_place": place})
                i = 0
            seg = segments[i]
            later = []
            for candidate in bumps[bump_index + 1:]:
                if isinstance(candidate, (tuple, list)) and len(candidate) == 2: candidate = {"dir": candidate[0], "shift": candidate[1]}
                if not isinstance(candidate, dict): continue
                candidate_at = candidate.get("at") if candidate.get("at") is not None else through if through is not None else self.odometer.seq
                candidate_i = next((j for j, item in enumerate(segments) if item["end"] is not None and candidate_at is not None and candidate_at <= item["end"]), len(segments) - 1)
                if candidate_i == i and candidate_at is not None: later.append(candidate_at)
            last = max([*(m.get("at") for m in [*seg.get("_bumps", []), *seg.get("_presses", [])] if m.get("at") is not None), *later, at], default=None)
            if seg.get("cut") and at is not None and at == last:
                move["crossing"] = True
                seg.setdefault("_presses", []).append(move)
            else:
                seg.setdefault("_bumps", []).append(move)
        for seg in segments:  # per-step log capped at 40 segments; fate is filled in by fold/travel
            seg["_log"] = {"start": seg.get("start"), "end": seg.get("end"), "cut": seg["cut"], "gap": seg["gap"], "frames": seg["frames"], "uncertain": seg["uncertain"], "px": [sum(m[i + 1] for m in seg["moves"]) for i in (0, 1)], "screen": seg["_screen"].get("screen") if isinstance(seg["_screen"], dict) else None, "place": seg["_place"], "bumps": [[m.get("dir"), m.get("at")] for m in seg.get("_bumps", [])], "presses": [[m.get("dir"), m.get("at"), True] if m.get("crossing") else [m.get("dir"), m.get("at")] for m in seg.get("_presses", [])]}
            if len(stats["segments"]) < 40: stats["segments"].append(seg["_log"])
        return segments
    def odometer_start(self, through, place, step, next_per=None, next_place=None):
        segments = self._odometer_drain(through, place, step, next_per=next_per, next_place=next_place)
        stop = next((i for i, seg in enumerate(segments) if seg.get("cut") or seg.get("gap")), len(segments))
        for segment in segments[:stop]: self._odometer_fold(segment, place, step)
        if stop < len(segments):
            if segments[stop].get("cut"): self._odometer_fold(segments[stop], place, step)
            dropped = segments[stop + 1:] if segments[stop].get("cut") else segments[stop:]
            self._odo_stats["dropped"] += _log_count(dropped); self._settle(dropped, "dropped")
        return any(segment.get("cut") for segment in segments)
    def _settle(self, segments, fate):  # tag each segment's logs; a log drained on an earlier step is logged again on this step's row (per-step log cap 40; the counters count every segment)
        _fate(segments, fate)
        if self._odo_stats is None: return
        logged = {id(log) for log in self._odo_stats["segments"]}
        for segment in segments:
            for log in segment.get("_logs", [segment.setdefault("_log", {})]):
                if id(log) not in logged and len(self._odo_stats["segments"]) < 40: self._odo_stats["segments"].append(dict(log)); logged.add(id(log))
    def _odometer_fold(self, segment, place, step):
        if self._held is not None:
            self._held["segments"].append(segment); self._settle([segment], "held")
            return None
        screen, place = segment.get("_screen"), segment.get("_place", place)
        screen_name = screen.get("screen") if isinstance(screen, dict) else None
        world_type = screen_name == "world" or screen_name in ("dialogue", "menu") and (self.mem.get("places", place) or {}).get("screen") == "world"
        if not world_type or segment.get("gap"):
            self._settle([segment], "dropped")
            if self._odo_stats is not None: self._odo_stats["dropped"] += _log_count([segment])
            if segment.get("cut") or segment.get("gap"): self._odo_px = (0, 0)
            return None
        if not self.tile_px or place == self.mem.unplaced:
            self._settle([segment], "dropped")
            if self._odo_stats is not None: self._odo_stats["dropped"] += _log_count([segment])
            if segment.get("cut") or segment.get("gap"): self._odo_px = (0, 0)
            return None
        moves, px = [], list(self._odo_px); tile_delta, prev_delta, origin, last_dir = [0, 0], [0, 0], self.pos, None
        press, pending = None, []
        def flush():
            nonlocal press
            for item in pending:
                if press and moves and moves[-1].get("_press") is press and moves[-1]["dir"] == item["dir"]:
                    old = moves[-1]["shift"]; moves[-1]["shift"] = (old[0] + item["shift"][0], old[1] + item["shift"][1])
                else: moves.append({**item, "_press": press} if press else item)
            pending.clear(); press = None
        events = [(m.get("at"), 1, m) for m in segment.get("_bumps", [])]
        events.extend((m.get("at"), 1, m) for m in segment.get("_presses", []))
        events.extend((seq, 0, (dx, dy, held)) for seq, dx, dy, held in segment["moves"])
        for _seq, kind, move in sorted(events, key=lambda e: (e[0], e[1])):
            if kind == 1:
                flush()
                move["_tile"] = (origin[0] + tile_delta[0], origin[1] + tile_delta[1])
                if move.get("crossing"):
                    if move.get("dir") in DIRS: move.update(_resolved="moved", _target=(move["_tile"][0] + DIRS[move["dir"]][0], move["_tile"][1] + DIRS[move["dir"]][1]))
                    continue
                if move.get("shift") in ((0, 0), 0) and move.get("dir") in DIRS:
                    at = (origin[0] + tile_delta[0], origin[1] + tile_delta[1]); target = (at[0] + DIRS[move["dir"]][0], at[1] + DIRS[move["dir"]][1])
                    self._promote(i for i, tile in self.entity_tiles.items() if tile == target)
                    moves.append(move)
                elif move.get("no_response") and move.get("shift") is None and move.get("dir") in DIRS: # unrelated text drops a real bump; text-only actions never become walls, and failure notes persist
                    self._silent.append({"place": place, "tile": move["_tile"], "dir": move["dir"], "step": step, "actors": sorted(self.actor_tiles)})
                elif move.get("dir") in DIRS: press = move
                continue
            dx, dy, _held = move; px[0] += dx; px[1] += dy
            after = [round(-v / self.tile_px) for v in px]
            for axis, unit in enumerate(after[i] - prev_delta[i] for i in (0, 1)):
                if not unit: continue
                direction = ("RIGHT" if unit > 0 else "LEFT") if axis == 0 else ("DOWN" if unit > 0 else "UP")
                shift = [-self.tile_px if unit > 0 else self.tile_px, 0] if axis == 0 else [0, -self.tile_px if unit > 0 else self.tile_px]
                if press: pending.append({"dir": direction, "shift": tuple(v * abs(unit) for v in shift)})
                else: moves.extend({"dir": direction, "shift": tuple(shift)} for _ in range(abs(unit)))
                tile_delta[axis] += unit; last_dir = direction
            prev_delta = after
        flush()
        if not segment.get("gap") and moves: self.pos = fold(self.mem, place, self.pos, moves, self.tile_px, step, actors=self.actor_tiles)
        self._odo_px = (0, 0) if segment.get("cut") or segment.get("gap") else tuple(px[i] + self.tile_px * prev_delta[i] for i in (0, 1))
        self._settle([segment], "folded")
        return last_dir
    @staticmethod
    def _join_odometer_segments(segments):
        joined = []
        for segment in segments:
            if joined and joined[-1].get("cut") is None and not joined[-1].get("gap") and joined[-1].get("end") is not None and segment.get("start") == joined[-1]["end"] + 1:
                prior = joined[-1]; prior["moves"].extend(segment["moves"]); prior["frames"] += segment["frames"]; prior["uncertain"] += segment["uncertain"]
                prior["end"], prior["cut"], prior["gap"] = segment["end"], segment["cut"], segment["gap"]
                if prior.get("arrival") is None: prior["arrival"] = segment.get("arrival")
                prior.setdefault("_logs", [prior.setdefault("_log", {})]).extend(segment.get("_logs", [segment.setdefault("_log", {})]))
            else: joined.append(dict(segment, moves=list(segment["moves"]), _log=segment.setdefault("_log", {}), _logs=[segment.setdefault("_log", {})]))
        return joined
    def prepare(self, skill, place, scene_cut, step, through=None):
        repeated = bool(self._prepared and self._prepared[0] is skill and self._prepared[1:3] == (place, step))
        if not repeated:
            for move in getattr(skill, "moves", []):
                if isinstance(move, dict) and move.get("no_response"): self.no_response += 1
                elif move is not None and (move.get("shift") if isinstance(move, dict) else move[1]) is not None: self.no_response = 0
        after = getattr(skill, "after", None); after_frame = getattr(after, "frame", after)
        after_seq = (getattr(after, "frame_stamp", None) or {}).get("frame_seq") or getattr(after_frame, "info", {}).get("frame_seq")
        def late_cut_at(segments):
            for i, segment in enumerate(segments):
                if not segment.get("cut"): continue
                following = segments[i + 1] if i + 1 < len(segments) else None
                if after_seq is not None:
                    if following and following.get("start") is not None and following["start"] > after_seq: return i
                    if not following and segment.get("cut") == "blank" and segment.get("end") is not None and segment["end"] > after_seq: return i
                elif following and (arrival := following.get("arrival")) is not None and after_frame is not None and arrival.size == after_frame.size and arrival.tobytes() != after_frame.tobytes(): return i
            return None
        if skill is self._travelled:  # travel already folded pos up to the exit tile; an open cut still crosses from there
            moves = skill.moves; prior = getattr(self, "_travel_segments", []); self._travel_segments = []
            late = self._odometer_drain(through, place, step) if through is not None else []
            cut_at = late_cut_at(late)
            if cut_at is None and scene_cut and not self._travel_cut: cut_at = next((i for i, segment in enumerate(late) if segment.get("cut")), None)
            last_unit = None
            if not self._travel_open:
                for segment in late[:cut_at + 1 if cut_at is not None else len(late)]:
                    last_unit = self._odometer_fold(segment, place, step) or last_unit
                if cut_at is not None or scene_cut and not self._travel_cut: self._travel_open = self._travel_cut = True
                self._prepared_segments = late if cut_at is not None else []
            else: self._prepared_segments = [*prior, *late]
            press_dir = (moves[-1].get("dir") if isinstance(moves[-1], dict) else moves[-1][0]) if moves else None
            cut_dir = press_dir if self._travel_open and press_dir else last_unit
            self._prepared_forced = bool((self._prepared_segments or prior) and any(move[3] not in DIRS for move in (self._prepared_segments or prior)[0]["moves"]))
            self._prepared_scene_cut = scene_cut or self._travel_cut or cut_at is not None
            self._prepared = (skill, place, step, cut_dir, self.pos); return {"cut_dir": cut_dir, "exit_key": (*self.pos, cut_dir) if cut_dir and self.tile_px else None}
        through = through if through is not None else getattr(getattr(skill, "after", None), "info", {}).get("frame_seq", self.odometer.seq)
        prior = self._prepared_segments if repeated else []
        prior_cut = bool(repeated and self._prepared_scene_cut)
        moves = getattr(skill, "moves", []); segments = self._odometer_drain(through, place, step, () if repeated else moves)
        self._prepared_segments = [*prior, *segments]
        self._prepared_scene_cut = scene_cut or (self._prepared_scene_cut if repeated else False) or late_cut_at(self._prepared_segments) is not None
        first = segments[0] if segments else None; last_unit = self._odometer_fold(first, place, step) if first and not prior_cut else None
        evidence = prior[0] if prior else first
        self._prepared_forced = bool(evidence and any(move[3] not in DIRS for move in evidence["moves"]))
        for move in moves:
            if isinstance(move, dict) and move.get("dir") in DIRS: last_press = move.get("dir")
        cut_dir = (locals().get("last_press") or last_unit or (self._prepared[3] if repeated else None)) if self._prepared_scene_cut else None
        self._prepared = (skill, place, step, cut_dir, self.pos)
        return {"cut_dir": cut_dir, "exit_key": (*self.pos, cut_dir) if cut_dir and self.tile_px else None}

    def failed_push(self, skill, place, start, direction, step):
        moves = skill.moves
        if direction not in DIRS or not moves or not self.tile_px or place == self.mem.unplaced: return
        tile = self._travel_push_from if skill is self._travelled and self._travel_push_from is not None else moves[-1].get("_tile", tuple(start)) if isinstance(moves[-1], dict) else tuple(start)  # the odometer records the tile where the final press began
        shift = moves[-1].get("shift") if isinstance(moves[-1], dict) else moves[-1][1]
        if shift not in ((0, 0), 0): push_failed(self.mem, place, tile, direction, step)
    def after(self, skill, place, next_place, scene_cut, step):  # call after prepare() for the same step
        through = getattr(self, "_odo_through", self.odometer.seq); self._odo_through = None
        if skill is self._travelled and not self._travel_open:
            self.current_place = next_place
            for segment in self._odometer_drain(through, next_place, step): self._odometer_fold(segment, next_place, step)
            return {"known_exit": None}
        cut_dir = self._prepared[3]
        known_exit = exit_to(self.mem, place, self.pos, cut_dir) if scene_cut and cut_dir else None
        segments = self._join_odometer_segments([*getattr(self, "_prepared_segments", []), *self._odometer_drain(through, place, step)])
        self._prepared_segments = []
        after_cut = False
        for segment in segments:
            if after_cut: segment["_screen"], segment["_place"] = self._odo_screen, next_place
            after_cut |= segment.get("cut") is not None or segment.get("gap", False)
        if scene_cut and next_place != place:
            last = segments[-1] if len(segments) > 1 else None
            dropped = segments[1:-1]; self._odo_stats["dropped"] += _log_count(dropped); self._settle(dropped, "dropped")
            arrival = last.get("arrival") if last else None
            view = self._seen_at(next_place); located = self._locate(next_place, arrival or getattr(skill, "after", None))
            delta = tuple(round(-sum(move[i + 1] for move in last["moves"]) / self.tile_px) for i in (0, 1)) if view and view[1] == "view" and last and self.tile_px else (0, 0)
            arrival_pos = tuple(located[i] - delta[i] for i in (0, 1)); self.pos = arrival_pos; self._prepared = (*self._prepared, arrival_pos)
            self._odo_px = (0, 0)
            if len(segments) > 1: self._odometer_fold(last, next_place, step)
            if cut_dir: self._cross(place, self._prepared[4], next_place, arrival_pos, step)  # a crossing takes a press in a direction
            self.drift = self.drift_ref = None
            self.entity_tiles = self.entity_ids = {}
        else:
            if self._held is None and scene_cut and next_place == place and (self._odo_screen or {}).get("screen") != "world":
                cut_at = next((i for i, segment in enumerate(segments) if segment.get("cut")), len(segments) - 1)
                last_dir = self._prepared[3]; folded_dir = None
                for segment in segments[1:cut_at + 1]: folded_dir = self._odometer_fold(segment, place, step) or folded_dir
                last_dir = last_dir or folded_dir
                self._held = {"src": place, "tile": self.pos, "dir": last_dir, "segments": segments[cut_at + 1:]}
            else:
                for segment in segments[1:]: self._odometer_fold(segment, place, step)
        return {"known_exit": known_exit}
    def _cross(self, src, tile, dst, arrive, step):
        """Count a crossing on its departure tile only."""
        if tile: self._count(src, tuple(tile), dst, step)
    def _count(self, place, at, other, step):  # one crossing counted on one side of an exit
        key = _cross_key(place, at, other)
        row = self.mem.get("crossings", key) or {"id": key, "n": 0}
        if row.get("miss"): row = {**row, "miss": 0}
        self.mem.upsert("crossings", {**row, "n": row["n"] + 1, "last": step})
    def unseen_cross(self, src, dst, step):  # a place change first seen at the next observation: pos is still in src, so its exit tile is the one within 1
        if self._held is not None: return
        hits = [r for r in self.mem.rows("tiles") if r.get("place") == src and (r.get("exit") or {}).get("to") == dst and max(abs(r["x"] - self.pos[0]), abs(r["y"] - self.pos[1])) <= 1]
        if len(hits) == 1: self._cross(src, (hits[0]["x"], hits[0]["y"]), dst, hits[0]["exit"].get("arrive"), step)
        # no exit tile within 1 of pos (or two): the crossing is not counted
    def _where(self, tile):  # ", 2 left, 1 up" from you; nothing when the tile or where you stand is unknown (an unplaced place): no invented distance
        return f", {_away(self.pos, tile)}" if tile and self.current_place != self.mem.unplaced else ""
    def _seen_at(self, place):
        hit = getattr(self.mem, "arrival", None)
        return (tuple(hit[1]), hit[2]) if hit and hit[0] == place else None
    def _locate(self, place, frame=None):
        """Where you stand on entering place: the tile the identifying match handed over, else a stored view of place, else unknown.
        an unknown position (Memory.unplaced) stops tiles, folding and new views until a stored view of the place matches; a place
        with no view near any tile you can reach stays unplaced, add a re-anchor on a crossed exit if that happens"""
        arrival = self._seen_at(place); tile = arrival[0] if arrival else None
        if frame is not None and self.tile_px and (tile is None or arrival and arrival[1] == "inferred") and (hit := self.mem.seen_view(frame, None, None, self.tile_px, only=place)):
            view = tuple(hit[1])
            if arrival and arrival[1] == "inferred" and (row := self.mem.get("tiles", getattr(self.mem, "arrival_exit", None))): self.mem.upsert("tiles", {**row, "exit": {**row["exit"], "arrive": list(view), "src": "observed", "settled": True}})
            tile = view
        self.mem.unplaced = None if tile is not None else place
        return tile if tile is not None else self.pos
    def mark_exit(self, place, direction, to, arrive, step):
        mark_exit(self.mem, place, self._prepared[4], direction, to, self._prepared[5] if len(self._prepared) > 5 else arrive, step)
    def _box(self, image, centre):
        t = self.tile_px; w, h = image.size
        x0, y0 = (min(max(round(centre[i] - t / 2), 0), max(n - t, 0)) for i, n in ((0, w), (1, h)))
        return (x0, y0, x0 + t, y0 + t)
    def _screen_things(self, per, frame, place, size, step):
        for i, e in enumerate(per.get("entities", [])):
            ident = self.entity_ids.get(i); row = self.mem.get("entities", ident) if ident else None
            kind = normalize_kind(e.get("kind"))
            if not row or kind == "player": continue
            if kind in TRANSIENT:
                # transient kinds are screen-anchored unless motion already decided them world/actor/self.
                anchor = row.get("anchor") if row.get("anchor") in ("world", "actor", "self") else "screen"
                if (row.get("anchor"), row.get("transient")) != (anchor, True): self.mem.upsert("entities", {**row, "anchor": anchor, "transient": True})
            elif isinstance(e.get("at"), list) and len(e["at"]) == 2:
                key = (str(e.get("name", "")).casefold(), kind, tuple(round(v, 2) for v in e["at"]))
                places = self._persist.setdefault(key, set()); places.add(place)
                if len(places) >= 2 and row.get("anchor") not in ("self", "screen"): self.mem.upsert("entities", {**row, "anchor": "screen"})
            if not self.tile_px or per.get("screen") != "world" or kind in TRANSIENT or not isinstance(e.get("at"), list) or len(e["at"]) != 2: continue
            row = self.mem.get("entities", ident)
            if row.get("anchor") != "screen": continue
            box = self._box(frame, [e["at"][k] * size[k] for k in (0, 1)])
            if row.get("region") != list(box): self.mem.upsert("entities", {**row, "region": list(box)})
            hud = self._hud.setdefault(ident, {"crop": None, "changed": None}); crop = frame.crop(box)
            if hud["crop"] is not None and changed(hud["crop"], crop) > .05: hud["changed"] = step
            hud["crop"] = crop
    def learn_outcomes(self, moves, place, step, screen, next_place):
        if not self.mem.looks: return
        moves = [m for m in moves if isinstance(m, dict) and m.get("dir") in DIRS and (m.get("_resolved") or m.get("no_response"))]
        for i, move in enumerate(moves):
            direction, outcome = move["dir"], move.get("_resolved", "blocked")
            if i == len(moves) - 1 and next_place != place: outcome = "cut"
            elif i == len(moves) - 1 and screen != "world" and next_place == place: outcome = "encounter"
            target = move.get("_target") or tuple(move.get("_tile", (0, 0))[axis] + DIRS[direction][axis] for axis in (0, 1))
            # sprite on tile changes its look; actor tiles are skipped today.
            if target not in self.actor_tiles: self.mem.learn_look(place, target, f"{direction}:{outcome}", step)

    def observe_after(self, per, frame, reused, place, size, step, before=None, skill=None):
        if self.unsettled or self._prepared_scene_cut and per.get("screen") != "world":
            self._observed_per = None
            return None
        for move in getattr(skill, "moves", []):
            if not isinstance(move, dict): continue
            shift, spot = move.get("shift"), move.get("self_at")
            if not self.tile_px or not isinstance(shift, tuple) or max(map(abs, shift)) < self.tile_px: continue
            if spot is None:
                self._self_contradictions = 0
            elif self.self_spot is None:
                # busy scenes can reject residuals; odometer-compensated residuals if acquisition stalls.
                self.self_spot, self._self_contradictions, self._self_from_motion = list(spot), 0, True
            elif not self._self_from_motion:
                self.self_spot, self._self_contradictions, self._self_from_motion = list(spot), 0, True
            elif max(abs(spot[i] - self.self_spot[i]) * size[i] for i in (0, 1)) > self.tile_px:
                self._self_contradictions += 1
                if self._self_contradictions >= 2: self.self_spot, self._self_contradictions, self._self_from_motion = None, 0, False
            else:
                self._self_contradictions = 0
        if place == self.mem.unplaced and frame is not None and self.tile_px and (hit := self.mem.seen_view(frame, None, None, self.tile_px, only=place)):
            self.pos, self.mem.unplaced = tuple(hit[1]), None; self._odo_px = (0, 0)  # a stored view says where you are: positions count again
        player = next((e for e in per.get("entities", []) if e.get("kind", "").casefold() == "player"), None)
        aa = self.self_spot if self._self_from_motion else self._anchor(per, size) if player else None
        tiles = self._tiles(per, aa, size, place)
        drift_fix, ids = None, {} if per.get("screen") != "world" else self.entity_ids
        observed = self._observation(per, size)
        world_screen = False
        if not reused:
            modal_screen = modal(per)
            world_screen = per.get("screen") == "world" and not modal_screen
            if per.get("screen") == "world": ids = self.mem.observe(observed, place, step, tiles, self._hits(observed))
        if not reused and world_screen and place and self.tile_px:
            current = {ids[i]: t for i, t in tiles.items() if i in ids}
            walked = self.tracker.moved()
            untracked = {ids[i] for i, e in enumerate(per.get("entities", []))
                         if i in ids and self._actor(ids[i], e) and
                         (ids[i] not in self.tracker.tracks or self.tracker.tracks[ids[i]]["status"] != "live")}
            pairs = self.entity_tiles.keys() & current.keys() - walked - untracked
            anchor = self.drift_ref or self.entity_tiles
            delta = [(tuple(anchor[i][j] - current[i][j] for j in (0, 1)), i) for i in pairs if i in anchor]
            if delta:
                dx, dy = (sorted(v[0][j] for v in delta)[len(delta) // 2] for j in (0, 1)); drift = (dx, dy) if (dx, dy) != (0, 0) else None
                at = self.mem.seen_view(frame, None, None, self.tile_px, only=place) if drift and drift == self.drift and frame is not None else None
                if at and tuple(at[1]) != (self.pos[0] + dx, self.pos[1] + dy): self.drift = self.drift_ref = None  # stored views say where we are: entity drift was noise
                elif drift and drift == self.drift:
                    self.pos = (self.pos[0] + dx, self.pos[1] + dy); self._odo_px = (0, 0); drift_fix = (dx, dy)
                    tiles = {i: (p[0] + dx, p[1] + dy) for i, p in tiles.items()}
                    for ident, tile in current.items():
                        row = self.mem.get("entities", ident)
                        if row: self.mem.upsert("entities", {**row, "tile": [tile[0] + dx, tile[1] + dy]})
                    self.drift = self.drift_ref = None
                else: self.drift, self.drift_ref = drift, anchor if drift else None
        if not reused:
            self.entity_ids = ids
            self._observed_per = per; self._follow(per, self.entity_ids, aa, size, frame, reused, step)
        if not reused:
            stored = any(self.mem._home(v["place"])[0] == place and
                         tuple(v["pos"][i] + self.mem._home(v["place"])[1][i] for i in (0, 1)) == tuple(self.pos)
                         for v in self.mem.rows("views"))
            if world_screen and self.tile_px and not stored and frame is not None:
                hit = self.mem.seen_view(frame, "world", place, self.tile_px)
                if hit:
                    other, tile = hit[:2]; off = tuple(tile[i] - self.pos[i] for i in (0, 1)); prior = getattr(self, "_closure", None)
                    if prior and prior[:2] == (other, off) and prior[2] != self.pos:
                        row, known = self.mem.get("places", place) or {}, self.mem.get("places", other) or {}
                        if row.get("first", step) >= known.get("first", step):
                            src, dst, offset = place, other, off
                        else:
                            src, dst, offset = other, place, (-off[0], -off[1])
                        # pixel-identical interiors (e.g. two copies of one building) can false-merge; add a topology check (no crossing path between them) if one does.
                        if self.merge(src, dst, step, offset):
                            if src == place:
                                tiles = {i: (t[0] + offset[0], t[1] + offset[1]) for i, t in tiles.items()}
                            place = self.current_place = dst
                            self.entity_ids = {i: self.canon(f"thing:{ident}").split(":", 1)[1] for i, ident in self.entity_ids.items()}
                            self._closure = None
                    else: self._closure = (other, off, tuple(self.pos))
                else: self._closure = None
            else: self._closure = None
        if per.get("screen") == "world":
            self._screen_things(per, frame, place, size, step)
            self._tiers(per, place, self.entity_ids)
        self._record_view(per, frame, reused, place, size, step, aa, self.entity_ids)
        if per.get("screen") == "world": self.entity_tiles = {self.entity_ids[i]: p for i, p in tiles.items() if i in self.entity_ids}
        self._travelled = None
        return drift_fix

    def state(self):
        return {"pos": self.pos, "region": self.region, "drift": self.drift, "drift_ref": self.drift_ref, "entity_tiles": self.entity_tiles,
                "held": _checkpoint(self._held) if self._held else None, "silent": _checkpoint(self._silent),
                "entity_ids": self.entity_ids, "legend": self.legend, "legend_place": self.legend_place,
                "last_miss_hash": self._last_miss_hash,
            "last_actor_miss_hash": self._last_actor_miss_hash,
                "self_spot": self.self_spot, "self_contradictions": self._self_contradictions,
                "self_from_motion": self._self_from_motion,
                "hud_changed": {k: v["changed"] for k, v in self._hud.items() if v["changed"] is not None}}

    def restore(self, state):
        self.region = state.get("region")
        self.pos, self.drift = tuple(state.get("pos", (0, 0))), tuple(state["drift"]) if state.get("drift") else None
        self._odo_px, self._prepared_segments = (0, 0), []
        self._held = state.get("held")
        self._silent = state.get("silent", [])
        self.drift_ref, self.entity_tiles = state.get("drift_ref"), state.get("entity_tiles", {})
        self.entity_ids = {int(i): v for i, v in state.get("entity_ids", {}).items()}
        self.legend = dict(state.get("legend") or {})
        self.legend_place = state.get("legend_place")
        self._last_miss_hash = state.get("last_miss_hash", {})
        self._last_actor_miss_hash = state.get("last_actor_miss_hash", {})
        self.self_spot = state.get("self_spot")
        self._self_contradictions = int(state.get("self_contradictions", 0))
        self._self_from_motion = bool(state.get("self_from_motion", False))
        self._hud = {k: {"crop": None, "changed": v} for k, v in state.get("hud_changed", {}).items()}
    def _paths(self, start, avoid=()):  # one path per destination, through _exits' representative door of each exit: the same door the options show
        live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
        paths, queue = {start: []}, [start]
        for p in queue:
            for rec in (self._exits(p, live) if p in live else ()):
                if rec["option_status"] != "refuted" and rec["doors"] and rec["to"] not in paths and rec["to"] not in avoid: paths[rec["to"]] = [*paths[p], (p, rec)]; queue.append(rec["to"])
        return paths
    def beyond(self, place, screen=()):
        """What lies beyond each verified exit of place: for every place reachable through it (never back through place), its unused
        (unverified) exits and unexplored edges (untried edges into unseen cells), counted per place then summed. dead_end: place has no unexplored edge or unverified exit and
        exactly one verified exit leads to anything unexplored (through: that exit's tile). Pure: writes nothing, asks no model."""
        live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
        def here(pid, exits): return sum(x["status"] == "unverified" for x in exits), (len(unexplored(self.mem, pid)) if self.tile_px else 0)
        own = self._exits(place, live, screen)
        own_unused, own_unexplored = here(place, own)
        exits = {}
        for x in own:
            if x["status"] != "verified" or not x["dest"] or x["dest"] == place or not x["tile"]: continue
            unused = unexp = 0; labels = []
            for pid in self._paths(x["dest"], avoid={place}):
                u, e = here(pid, self._exits(pid, live)); unused += u; unexp += e; labels.append(self.place_label(pid))
            exits[tuple(x["tile"])] = {"unused_exits": unused, "unexplored": unexp, "places": labels}
        beyond = [t for t, v in exits.items() if v["unused_exits"] + v["unexplored"] > 0]
        dead_end = not own_unused and not own_unexplored and len(beyond) == 1
        return {"exits": exits, "dead_end": dead_end, "through": beyond[0] if dead_end else None}
    def canon(self, ref):
        kind, _, ident = str(ref or "").partition(":")
        if kind == "place":
            return f"place:{self.canon_place(ident)}"
        if kind == "thing":
            seen = set()
            while (row := self.mem.get("entities", ident)) and row.get("state") == "merged" and row.get("into") and ident not in seen:
                seen.add(ident); ident = row["into"]
            return f"thing:{ident}"
        return ref

    def leads_to(self, ref):
        """Observed live places entered through this canonical thing."""
        canonical = self.canon(ref)
        if not str(canonical or "").startswith("thing:"): return []
        ident = canonical.split(":", 1)[1]
        thing = self.mem.get("entities", ident)
        if not thing: return []
        own = self.canon_place(thing.get("place"))
        places = set()
        for row in self.mem.rows("relations"):
            if row.get("p") != "leads_to" or row.get("src") != "observed" or row.get("state") != "live" or row.get("sup", 0) <= row.get("con", 0): continue
            if self.canon(f"thing:{row.get('s')}") != canonical: continue
            place = self.canon_place(row.get("o"))
            target = self.mem.get("places", place)
            if place != own and target and target.get("screen") == "world" and target.get("state") != "merged": places.add(place)
        return [f"place:{place}" for place in sorted(places)]

    def known(self, ref):
        canonical = self.canon(ref)
        kind, _, ident = str(canonical or "").partition(":")
        if kind == "place": return bool(self.mem.get("places", ident))
        if kind == "thing": return (self.mem.get("places", (self.mem.get("entities", ident) or {}).get("place")) or {}).get("screen") == "world"
        if kind == "exit" and self.current_place:
            try: tile = tuple(map(int, ident.split(",")))
            except ValueError: return False
            live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
            return any(x["tile"] == tile or any(d["tile"] == tile for d in x["doors"]) for x in self._exits(self.current_place, live))
        return False

    def ref(self, text):
        text = str(text or "").strip()
        if not text: return None
        if text.casefold() in {"e", "exit e"}:
            live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
            exits = [x for x in self._exits(self.current_place, live) if x["status"] == "verified" and x["dest"]] if self.current_place else []
            return f"place:{exits[0]['dest']}" if len(exits) == 1 else None
        transient = self._listed_frontiers(self.current_place) if self.current_place else []
        forms = lambda r: {r.get("name", _frontier_name(r)), f"{r.get('side', '')} {r.get('letter', '')}", f"frontier {r.get('letter', '')}", f"frontier {r.get('letter', '')} {r.get('side', '')}"} | ({r["letter"]} if str(r.get("letter", "")).startswith("F") else set())  # every form the view prints
        frontier = [r for r in transient if text.casefold() in {f.casefold() for f in forms(r)}]
        if (row := next((r for r in transient if r.get("id") == text), None)): return f"thing:{row['id']}"
        transient_id = text.removeprefix("thing:") if text.startswith("thing:frontier:") else text
        if transient_id.startswith("frontier:") and ((row := self.mem.get("entities", transient_id)) and row.get("src") == "map" or any(r.get("id") == transient_id for r in transient)): return f"thing:{transient_id}"
        if text.startswith("frontier:") and (row := self.mem.get("entities", text)) and row.get("src") == "map": return f"thing:{text}"
        if len(frontier) == 1: return f"thing:{frontier[0]['id']}"
        if text.startswith(("thing:", "exit:", "place:")) and self.known(text):
            ref = self.canon(text)
            return ref if not ref.startswith("place:") or (self.mem.get("places", ref.split(":", 1)[1]) or {}).get("screen") == "world" else None
        places = [p for p in self.mem.rows("places") if p.get("state") != "merged" and p.get("screen") == "world"]
        if any(p["id"] == text for p in places): return f"place:{text}"
        if self.mem.get("places", text):
            ref = self.canon(f"place:{text}")
            return ref if (self.mem.get("places", ref.split(":", 1)[1]) or {}).get("screen") == "world" else None
        maps = {p["id"] for p in places if p.get("screen") == "world"}  # things on a title or menu screen before any map are no targets
        if (row := self.mem.get("entities", text)) and row.get("place") in maps: return self.canon(f"thing:{text}")
        key = text.casefold()
        labelled = [p for p in places if self.place_label(p["id"]).casefold() == key]
        if len(labelled) == 1: return f"place:{labelled[0]['id']}"
        area = [p for p in places if re.sub(r" (?:\(looks like|\[).*$", "", self.place_label(p["id"]), flags=re.IGNORECASE).casefold() == key]
        if len(area) == 1: return f"place:{area[0]['id']}"
        legacy = [p for p in places if key == f"place {p['id'].rsplit('_', 1)[-1]}" and p['id'].rsplit("_", 1)[-1].isdigit()]
        if len(legacy) == 1: return f"place:{legacy[0]['id']}"
        if (match := re.search(r"\s+\[([^\[\]]+)\]$", text)) and self.canon_place(match[1]) in maps:
            return self.canon(f"place:{match[1]}")
        named = [p for p in places if key in {n.casefold() for n in [place_name(p), p.get("called"), *place_aliases(p)] if n}]
        if len(named) == 1: return f"place:{named[0]['id']}"
        things = self._named_things(text)
        if len(things) == 1: return f"thing:{things[0]['id']}"
        if (match := re.fullmatch(r"(?:(?:thing|landmark)\s+)?(\S)", text, re.IGNORECASE)):
            return self.legend.get(match[1])
        return None

    def _named_things(self, text):  # live things on a world map whose name or alias is text
        maps = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged" and p.get("screen") == "world"}
        key = str(text or "").strip().casefold()
        things = [e for e in self.mem.rows("entities") if e.get("src") != "map" and e.get("state") != "merged" and e.get("place") in maps
                  and key in {str(n).casefold() for n in [e.get("name"), e.get("called"), *e.get("aliases", [])] if n}]
        here = [e for e in things if e["place"] == self.current_place]
        return here if len(things) > 1 and len(here) == 1 else things  # a name shared across places means the one here

    def ties(self, text):  # a name that several things share, which ref() cannot pick: each candidate's ref with its place's label
        things = self._named_things(text)
        return [(f"thing:{e['id']}", self.place_label(e["place"])) for e in things] if len(things) > 1 else []

    def exit_route(self, ref):  # (from, to) place refs of a thing named as an exit; None until its door's destination is known
        kind, _, ident = str(self.canon(ref) or "").partition(":")
        row = self.mem.get("entities", ident) if kind == "thing" else None
        if not row or not row.get("tile") or not row.get("place"): return None
        pid, tile = self.canon_place(row["place"]), tuple(row["tile"])
        live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
        exit = next((x for x in self._exits(pid, live) if x.get("ident") == ident or x["tile"] == tile or any(d["tile"] == tile for d in x["doors"])), None)
        return (f"place:{pid}", f"place:{exit['dest']}") if exit and exit.get("dest") else None

    def is_exit(self, ref):
        kind, _, ident = str(self.canon(ref) or "").partition(":")
        row = self.mem.get("entities", ident) if kind == "thing" else None
        return bool(row and _memory_is_exit(row.get("kind"), row.get("name")))

    def history(self, ref, place=None):
        canonical = self.canon(ref)
        kind, _, ident = str(canonical or "").partition(":")
        if kind == "place":
            row = self.mem.get("places", ident)
            return {k: row[k] for k in ("visits", "first", "last") if k in row} if row else {}
        if kind == "exit":
            place = place or self.current_place
            try: tile = tuple(map(int, ident.split(",")))
            except ValueError: return {}
            live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
            exit = next((x for x in self._exits(place, live) if x["tile"] == tile or any(d["tile"] == tile for d in x["doors"])), None) if place else None
            if not exit: return {}
            row = self.mem.get("tiles", f"{place}@{tile[0]},{tile[1]}") or {}
            return {"status": exit["status"], "uses": exit["uses"], "dest": exit["dest"], "reason": exit["reason"], "blocked": row.get("blocked", [])}
        if kind != "thing" or not (row := self.mem.get("entities", ident)): return {}
        says = [r for r in self.mem.rows("relations") if r.get("s") == ident and r.get("p") == "says"]
        latest = max(says, key=lambda r: r.get("step", 0), default=None)
        text = latest.get("text", latest.get("o") or latest.get("why")) if latest else None
        result = {"called": row.get("called"), "talked": None, "checked": None,
                  "walked_into": sum(r.get("con", 0) for r in self.mem.rows("relations")
                                      if r.get("s") == ident and r.get("p") == "does_nothing"),
                  "status": row.get("status"), "last": row.get("last")}
        if latest:
            if _actor(row): result["talked"] = {"steps": sorted({s for r in says for s in r.get("ev", [])} or {latest.get("step")}), "text": text}
            else: result["checked"] = text
        return result

    def reachable(self, ref, per, place):  # the loop's go_to test, shared so a row is offered only if it executes: resolves, and is on screen or has travel legs
        found = self.resolve(ref, per, place)
        if not found or found["kind"] == "screen": return bool(found)
        held, self.actor_tiles = self.actor_tiles, frozenset()  # an actor in the way blocks only for now: the row stays, a failed try is recorded
        try: return self.plan(found) is not None
        finally: self.actor_tiles = held
    def resolve(self, name, per, place):
        ref = self.ref(name)
        if ref:
            kind, _, ident = ref.partition(":")
            if kind == "thing":
                if not str(name).strip().startswith("thing:") and not ((self.mem.get("entities", ident) or {}).get("src") == "map"):
                    screen = [(i, e) for i, e in enumerate(per.get("entities", [])) if e.get("name") and
                              (_distance(e.get("name", ""), name) <= 1 or str(e.get("called", "")).casefold() == str(name).casefold())]
                    if screen:
                        i, e = min(screen, key=lambda pair: (_distance(pair[1].get("name", ""), name), pair[0]))
                        ident = self.entity_ids.get(i)
                        return {"kind": "screen", "place": place, "tile": self.entity_tiles.get(ident), "id": ident, "stale": False}
                row = self.mem.get("entities", ident)
                if row and row.get("place") and (self.mem.get("places", row["place"]) or {}).get("state") == "merged": row = None
                if row:
                    idx = next((i for i, entity_id in self.entity_ids.items() if entity_id == ident), None)
                    if idx is not None: return {"kind": "screen", "place": place, "tile": self.entity_tiles.get(ident), "id": ident, "stale": False}
                    if row.get("tile"): return {"kind": "memory", "place": row.get("place"), "tile": tuple(row["tile"]), "id": ident, "stale": row.get("status") == "stale"}
            elif kind == "exit":
                try: tile = tuple(map(int, ident.split(",")))
                except ValueError: tile = None
                live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
                exit = next((x for x in self._exits(place, live) if tile and (x["tile"] == tile or any(d["tile"] == tile for d in x["doors"]))), None)
                if exit: return {"kind": "exit", "place": place, "tile": tile, "id": exit.get("ident"), "stale": False, "exit": exit}
            elif kind == "place": name = ident
        requested = re.sub(r"\s*×\d+$", "", str(name or "").strip())  # a grouped label ("vent ×3") resolves like its name
        if not requested: return None
        def matches(entity):
            return _distance(entity.get("name", ""), name) <= 1 or str(entity.get("called", "")).casefold() == name.casefold()
        def match_distance(entity):
            return min(_distance(entity.get("name", ""), name), _distance(entity.get("called", ""), name))
        places = [p for p in self.mem.rows("places") if p.get("state") != "merged"]
        live = {p["id"] for p in places}
        exact = next((p for p in places if requested == p["id"] or requested.casefold() == self.place_label(p["id"]).casefold()), None)
        if exact:
            incoming = [r for r in self.mem.rows("tiles") if r.get("place") in live and (r.get("exit") or {}).get("to") == exact["id"]]
            tile = (incoming[0].get("exit") or {}).get("arrive") if incoming else next(
                ((r["x"], r["y"]) for r in self.mem.rows("tiles") if r.get("place") == exact["id"] and r.get("floor") is True), None)
            return {"kind": "place", "place": exact["id"], "tile": tuple(tile) if tile else None, "id": exact["id"], "stale": False}
        name = requested.removeprefix("exit:").strip()
        dist = {p: len(path) for p, path in self._paths(place).items()}
        screen = [(i, e) for i, e in enumerate(per.get("entities", [])) if e.get("name") and matches({**e, "called": (self.mem.get("entities", self.entity_ids.get(i, "")) or {}).get("called", "")})]
        if screen: i, e = min(screen, key=lambda pair: (match_distance({**pair[1], "called": (self.mem.get("entities", self.entity_ids.get(pair[0], "")) or {}).get("called", "")}), -(self.mem.get("entities", self.entity_ids.get(pair[0], "")) or {}).get("seen", 0))); ident = self.entity_ids.get(i); return {"kind": "screen", "place": place, "tile": self.entity_tiles.get(ident), "id": ident, "stale": False}
        rows = [e for e in self.mem.rows("entities") if e.get("src") != "map" and e.get("state") != "merged" and e.get("place") in live and (self.mem.get("places", e["place"]) or {}).get("screen") == "world" and e.get("tile") and matches(e)]
        if rows: e = min(rows, key=lambda e: (str(e.get("called", "")).casefold() != name.casefold(), e["place"] != place, dist.get(e["place"], 10**9), -e.get("seen", 0))); return {"kind": "memory", "place": e["place"], "tile": tuple(e["tile"]), "id": e["id"], "stale": e.get("status") == "stale"}
        rows = [p for p in self.mem.rows("places") if p.get("id") in live and any(_distance(v, name) <= 1 for v in [p.get("name", ""), *p.get("aliases", [])])]
        if not rows: return None
        p = min(rows, key=lambda p: (p["id"] != place, dist.get(p["id"], 10**9), -p.get("visits", 0))); incoming = [r for r in self.mem.rows("tiles") if r.get("place") in live and (r.get("exit") or {}).get("to") == p["id"]]
        tile = (incoming[0].get("exit") or {}).get("arrive") if incoming else next(((r["x"], r["y"]) for r in self.mem.rows("tiles") if r.get("place") == p["id"] and r.get("floor") is True), None)
        return {"kind": "place", "place": p["id"], "tile": tuple(tile) if tile else None, "id": p["id"], "stale": False}

    def _shown(self, row, base):
        called = row.get("called")
        return f"{base}, maybe {called}" if called and (row.get("called_src") or {}).get("tier") == "text" else called or base

    def place_label(self, place):
        rows = [p for p in self.mem.rows("places") if p.get("state") != "merged"]
        row = self.mem.get("places", place)
        if not row: return place
        source = row.get("called_src") or {}
        name = str(row.get("called") or "").strip()
        if source.get("tier") == "text" and _nameable(name):
            duplicates = sum(str((p.get("called") or "")).casefold() == name.casefold() and (p.get("called_src") or {}).get("tier") == "text" for p in rows) > 1
            return f"{name} [{place}]" if duplicates else name
        def fallback(p):
            n = p["id"].rsplit("_", 1)[-1]
            hint = p.get("looks_like")
            hinted = self.mem.get("places", hint[0]) if hint else None
            looks_like = str(p.get("name") or p.get("called") or (hinted or {}).get("name") or (hinted or {}).get("called") or "").strip()
            return f"area {n if n.isdigit() else 1}" + (f" (looks like: {looks_like})" if looks_like else "")
        label = fallback(row)
        duplicates = any(p.get("id") != place and fallback(p).casefold() == label.casefold() for p in rows)
        return f"{label} [{place}]" if duplicates else label

    def here(self, place):
        unknown = ": the scene changed under the text; where you are is not known yet" if self.unsettled else ""
        if not place: return self.place_label(place) + unknown
        place = self.canon(place if str(place).startswith("place:") else f"place:{place}")
        label = self.label(place)
        entered = []
        seen = set()
        for thing in self.mem.rows("entities"):
            if thing.get("src") == "map" or thing.get("status") in ("gone", "merged") or thing.get("state") == "merged": continue
            ref = self.canon(f"thing:{thing['id']}")
            if ref in seen or f"thing:{thing['id']}" != ref: continue
            seen.add(ref)
            if place in self.leads_to(ref): entered.append(self.label(ref))
        hint = (self.mem.get("places", place.split(":", 1)[1]) or {}).get("looks_like")
        hinted = self.mem.get("places", hint[0]) if hint else None
        hint_label = (hinted or {}).get("name") or (hinted or {}).get("called") or (self.place_label(hint[0]) if hint else "")
        line = (f"{label}, entered through {', '.join(entered)}" if entered else label) + (f", partly looks like {hint_label} ({hint[1]})" if hint else "") + unknown
        line += self._spot_text(place.partition(":")[2] if place.startswith("place:") else place)
        offset = self._way_in_offset(place)
        return line + (f", now {offset} of where you came in" if offset else "")

    def _near_spot(self, place):
        spots = [e for e in self.mem.rows("entities") if e.get("kind") == "spot" and e.get("place") == place and e.get("tile")]
        if not spots: return None
        def distance(spot):
            x, y = spot["tile"]
            return abs(x - self.pos[0]) + abs(y - self.pos[1])
        spot = min(spots, key=lambda e: (distance(e), str(e.get("name", "")).casefold()))
        steps = distance(spot)
        if steps > 12: return None
        dx, dy = spot["tile"][0] - self.pos[0], spot["tile"][1] - self.pos[1]
        direction = "here" if not steps else ", ".join(f"{abs(n)} tiles {word}" for n, word in ((dx, "east" if dx > 0 else "west"), (dy, "south" if dy > 0 else "north")) if n)
        return spot["name"], spot.get("status", "maybe"), direction

    def _spot_text(self, place):
        spot = self._near_spot(place)
        if not spot: return ""
        name, status, distance = spot
        return f', near "{name}" ({"maybe, " if status == "maybe" else ""}{distance})'

    def name_here(self, name, keys, step):
        name = str(name or "").strip()
        place = self.mem.get("places", self.current_place) if self.current_place else None
        if not place or place.get("screen") != "world" or self.unsettled or self.mem.unplaced == self.current_place or not name or len(name) > 40 or not _nameable(name): return None
        normalized = _spot_name(name) or name.casefold()
        spots = [e for e in self.mem.rows("entities") if e.get("kind") == "spot" and e.get("place") == self.current_place and (_spot_name(e.get("name")) or str(e.get("name", "")).casefold()) == normalized]
        ident = re.sub(r"\s+", "_", normalized)
        spot = spots[0] if spots else {"id": f"spot:{self.current_place}:{ident}", "place": self.current_place, "tile": list(self.pos), "name": name, "kind": "spot", "src": "map", "status": "maybe", "named": step, "last_named": step, "why": []}
        why = list(spot.get("why", []))
        for key in keys if isinstance(keys, list) else [keys]:
            if key not in why: why.append(key)
        return self.mem.upsert("entities", {**spot, "src": "map", "why": why, "last_named": step})

    def confirm_spots(self, text, step):
        words = _spot_name(text).split()
        for spot in self.mem.rows("entities"):
            if spot.get("kind") != "spot" or spot.get("status") != "maybe" or step - spot.get("named", step) < 20: continue
            name = _spot_name(spot.get("name")).split()
            if name and any(words[i:i + len(name)] == name for i in range(len(words) - len(name) + 1)):
                self.mem.upsert("entities", {**spot, "status": "confirmed", "confirmed": step})

    def _way_in_offset(self, place):
        way_in = self._way_in(place)
        if way_in is None: return None
        dx, dy = self.pos[0] - way_in[0], self.pos[1] - way_in[1]
        if abs(dx) + abs(dy) < 3: return None
        return _away(way_in, self.pos)

    def _way_in(self, place):
        place = str(place).partition(":")[2] if str(place).startswith("place:") else str(place)
        if not place or place == self.mem.unplaced: return None
        crossings = [r for r in self.mem.rows("crossings") if r.get("id", "").rsplit(">", 1)[-1] == place and type(r.get("last")) is int]
        if not crossings: return None
        crossing = max(crossings, key=lambda r: r["last"])
        tile = self.mem.get("tiles", crossing["id"].partition(">")[0])
        arrive = ((tile or {}).get("exit") or {}).get("arrive")
        if not isinstance(arrive, (list, tuple)) or len(arrive) != 2: return None
        try: return tuple(map(int, arrive))
        except (TypeError, ValueError): return None

    def label(self, ref, place=None):  # place: where an exit ref's tile lies (exit refs carry no place); default the current place
        ref = self.canon(ref)
        kind, _, ident = str(ref or "").partition(":")
        if kind == "place": return self.place_label(ident)
        if kind == "thing":
            row = self.mem.get("entities", ident) or {}; name, votes = row.get("name") or self.place_label(ident), row.get("recent_names", [])
            others = [n for n, _ in Counter(v for v in votes if v != name).most_common(2)] if votes.count(name) < 3 else []  # unconfident: show the other names it was called lately
            return self._shown(row, f"{name} (or: {', '.join(others)})" if others else name)
        if kind == "exit":
            try: tile = tuple(map(int, ident.split(",")))
            except ValueError: tile = None
            live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
            exit = next((x for x in self._exits(place or self.current_place, live) if tile and (x["tile"] == tile or any(d["tile"] == tile for d in x["doors"]))), None)
            if exit: return exit["head"] or exit.get("name") or self.place_label(exit.get("dest"))
        return self.place_label(ident or ref)

    def _exits(self, pid, live, screen=()):
        """Exit records of place pid: the one source for World.options and the view. A record is a tile exit to a live place, or a thing
        named as an exit (remembered, or on screen as (index, entity, id)). Records to the same destination with tiles within 1 are one exit, and so is
        an unverified record with no destination within 1 of a verified one: the best record (crossed or observed, then a tile exit) gives its name. The representative door (crossed or observed before a guess, then row order) gives tile, dir, arrive, src; doors lists every tile exit of the group. Status: verified by departure crossings or an observed exit, refuted by blocked pushes, else unverified.
        Uses count only crossings departing through the exit's tiles. Sorted by tile row and column."""
        things = {tuple(e["tile"]): e for e in self.mem.rows("entities") if e.get("place") == pid and e.get("tile") and e.get("name")
                  and e.get("status", "remembered") != "gone" and _is_exit(e)}
        loose = []
        for i, e, ident in screen:  # on screen now: perception's name and index, the tile the world knows for it
            tile = self._tile(ident)
            row = {**(self.mem.get("entities", ident) or {}), "id": ident, "name": e["name"], "idx": i, "tile": tile}
            if tile: things[tile] = row
            else: loose.append(row)
        tiles = self.mem.rows("tiles")
        recs = []
        for r in tiles:
            edge = r.get("exit") or {}
            if r.get("place") == pid and edge.get("to") in live and edge["to"] != pid:
                tile = (r["x"], r["y"])
                recs.append({"tile": tile, "dir": edge.get("dir") or "", "dest": edge["to"], "pushed": True, "observed": edge.get("src") == "observed", "row": things.get(tile) or {},
                             "arrive": edge.get("arrive"), "src": edge.get("src")})
        covered = {rec["tile"] for rec in recs}
        for row in [*(e for t, e in things.items() if t not in covered), *loose]:
            recs.append({"tile": tuple(row["tile"]) if row.get("tile") else None, "dir": "", "dest": None, "pushed": False, "observed": False, "row": row, "placement": row.get("placement")})
        for rec in recs:
            row, dest, tile = rec["row"], rec["dest"], rec["tile"]
            rec.update(name=row.get("name"), ident=row.get("id"), idx=row.get("idx"))
            c = (self.mem.get("crossings", _cross_key(pid, tile, dest)) or {}) if tile and dest else {}
            partner = (self.mem.get("crossings", _cross_key(dest, tuple(rec["arrive"]), pid)) or {}) if dest and rec.get("arrive") else {}
            rec.update(n=c.get("n", 0) + partner.get("n", 0), last=max((v for v in (c.get("last"), partner.get("last")) if v is not None), default=None), miss=c.get("miss", 0))
            rec["alone"] = bool(rec["n"] or rec["observed"])
        groups = []  # a twin is found by destination and Chebyshev distance 1 against the group's best record only
        for rec in sorted(recs, key=lambda r: (not r["alone"], not r["observed"], not r["pushed"], _yx(r["tile"], r["name"] or r["dir"]))):
            twin = next((g for g in groups if (rec["dest"] and g[0]["dest"] == rec["dest"] or g[0]["alone"] and not rec["alone"] and not rec["dest"]) and rec["tile"] and g[0]["tile"]
                         and max(abs(g[0]["tile"][0] - rec["tile"][0]), abs(g[0]["tile"][1] - rec["tile"][1])) <= 1), None)  # an unverified thing with no destination next to a verified exit is that exit; a known other destination stays its own exit
            if twin is None: groups.append([rec])
            else: twin.append(rec)
        out = []
        for g in groups:
            best, dest = g[0], g[0]["dest"]
            doors = [m for m in g if m["pushed"]]  # tile exits of this exit, in preference order: crossed or observed before a guess, then row order
            door = doors[0] if doors else best  # the representative door: what display, _paths and plan all use
            steps = [m["last"] for m in g if m["n"] and m["last"] is not None]
            uses = max(sum(m["n"] for m in g), 1 if any(m["observed"] for m in g) else 0)
            name = best["name"] or next((m["name"] for m in g if m["name"]), None); dir_ = door["dir"]
            head = (name[5:].strip() if name.casefold().startswith("exit:") else name) if name else self.place_label(dest) if dest else dir_
            old_refuted = (not uses and any(self._refuted(pid, m["tile"]) for m in g)
                           or bool(doors) and all(m["miss"] >= 2 for m in doors))
            crossed = any(m["n"] for m in g)
            reasons = [self._exit_reason(pid, m["tile"], m.get("placement") or m["row"].get("placement")) for m in g] if not uses else []
            reason = next((r for r in reasons if r), "")
            refuted = not crossed and (old_refuted or bool(reason))
            if refuted and not reason: reason = f"walked into {max(m['miss'] for m in g)}×"
            status = "refuted" if refuted else "verified" if uses else "unverified"
            option_status = "verified" if crossed else "refuted" if old_refuted else "verified" if uses else "unverified"
            out.append({"tile": door["tile"], "dir": dir_, "dest": dest, "to": dest, "place": pid, "arrive": door.get("arrive"), "src": door.get("src"),
                        "doors": [{"tile": m["tile"], "dir": m["dir"], "to": dest, "arrive": m.get("arrive"), "src": m.get("src")} for m in doors],
                        "name": name, "head": head, "idx": next((m["idx"] for m in g if m["idx"] is not None), None),
                        "ident": next((m["ident"] for m in g if m["ident"]), None), "pushed": bool(doors), "uses": uses, "last": max(steps, default=None),
                        "status": status, "option_status": option_status, "crossed": crossed, "reason": reason, "placement": best["row"].get("placement")})
        return sorted(out, key=lambda x: _yx(x["tile"], x["name"] or x["dir"]))

    def _retired_frontier_cells(self, place):
        return {tuple(cell) for row in self.mem.rows("entities")
                if row.get("place") == place and row.get("kind") == "frontier" and row.get("src") == "map" and row.get("retired")
                for cell in row.get("cells", [])}
    def _frontier_cells(self, place):
        return (frontier_cells(self.mem, place) if self.tile_px else set()) - self._retired_frontier_cells(place)
    def frontiers(self, place, step=0, focus=None):
        """Refresh and return stable map handles for unexplored regions in one place."""
        cells = self._frontier_cells(place)
        old = [r for r in self.mem.rows("entities") if r.get("place") == place and r.get("kind") == "frontier" and r.get("src") == "map" and r.get("status") == "open"]
        focus_id = str(focus or "").partition(":")[2]
        focused = {tuple(c) for c in (self.mem.get("entities", focus_id) or {}).get("cells", [])}
        regions = _side_regions(cells, [(r["x"], r["y"]) for r in self.mem.rows("tiles") if r.get("place") == place and r.get("floor") is True] or [self.pos])
        candidates = []
        for ri, region in enumerate(regions):
            cx, cy = sum(x for x, _ in region) / len(region), sum(y for _, y in region) / len(region)
            for row in old:
                overlap = len(region & {tuple(c) for c in row.get("cells", [])})
                prior_cells = [tuple(c) for c in row.get("cells", [])] or [tuple(row.get("tile", (cx, cy)))]
                px, py = _centroid(prior_cells)
                if overlap: candidates.append((-overlap, (px-cx)**2 + (py-cy)**2, row["id"], ri))
        matched, used = {}, set()
        for _, _, ident, ri in sorted(candidates):  # greedy by shared cells: an id whose best region is taken keeps the next region it shares
            if ri not in matched and ident not in used: matched[ri] = ident; used.add(ident)
        walked = [(r["x"], r["y"]) for r in self.mem.rows("tiles") if r.get("place") == place and r.get("floor") is True] or [self.pos]
        lx, hx = min(x for x, _ in walked), max(x for x, _ in walked); ly, hy = min(y for _, y in walked), max(y for _, y in walked)
        ids = [int(r["id"].rsplit("-", 1)[1]) for r in self.mem.rows("entities") if r.get("kind") == "frontier" and r.get("id", "").rsplit("-", 1)[-1].isdigit()]
        next_id = max(ids, default=0) + 1
        old_by_id = {r["id"]: r for r in old}; current, resolved = set(), []
        for ri, region in enumerate(regions):
            xs, ys = [x for x, _ in region], [y for _, y in region]; cx, cy = sum(xs)/len(xs), sum(ys)/len(ys)
            side = _frontier_side(region, walked)
            tile = min(region, key=lambda p: ((p[0]-cx)**2 + (p[1]-cy)**2, p))
            ident = matched.get(ri)
            if not ident: ident = f"frontier-{next_id}"; next_id += 1
            prior = old_by_id.get(ident)
            if prior: letter = prior.get("letter", "A")
            else:
                taken = {r.get("letter") for r in self.mem.rows("entities") if r.get("place") == place and r.get("kind") == "frontier"}
                index = 0
                while _frontier_letter(index) in taken: index += 1
                letter = _frontier_letter(index)
            row = {"id": ident, "kind": "frontier", "src": "map", "place": place, "tile": list(tile), "cells": [list(p) for p in sorted(region)], "size": len(region), "side": side, "letter": letter, "status": "open", "first": prior.get("first", step) if prior else step, "last": step}
            row["name"] = _frontier_name(row)
            if row != self.mem.get("entities", ident): self.mem.upsert("entities", row)
            current.add(ident)
        for row in old:
            if row["id"] in current or row.get("status") == "resolved": continue
            row = {**row, "status": "resolved", "resolved_step": step, "resolved_from": list(self.pos)}; self.mem.upsert("entities", row); resolved.append(row)
        opened = [r for r in self.mem.rows("entities") if r.get("place") == place and r.get("kind") == "frontier" and r.get("src") == "map" and r.get("status") == "open"]
        span = max(1, self.size[0] // self.tile_px if self.size and self.tile_px else 10)
        for row in resolved:
            origin = tuple(row.get("resolved_from", self.pos)); center = tuple(row.get("tile", origin)); vector = (center[0]-origin[0], center[1]-origin[1])
            if vector == (0, 0):
                vector = {"north edge": (0, -1), "south edge": (0, 1), "east edge": (1, 0), "west edge": (-1, 0)}.get(row.get("side"), tuple(center[i] - _centroid(walked)[i] for i in (0, 1)))
            continues = [r["id"] for r in opened if any((tuple(b)[0]-center[0])**2 + (tuple(b)[1]-center[1])**2 <= span**2 and (tuple(b)[0]-center[0])*vector[0] + (tuple(b)[1]-center[1])*vector[1] > 0 for b in r.get("cells", []))]
            if row.get("continues") != continues: self.mem.upsert("entities", {**row, "continues": continues})
        return sorted((r for r in self.mem.rows("entities") if r.get("place") == place and r.get("kind") == "frontier" and r.get("src") == "map"), key=lambda r: r["id"])

    def frontier_entered(self, ref, previous, current, step):
        ident = str(ref).partition(":")[2]; row = self.mem.get("entities", ident) or {}
        prev = str(previous).partition(":")[2]; dest = str(current).partition(":")[2]
        if row.get("status") != "open" or row.get("place") != prev or (self.mem.get("places", dest) or {}).get("first") != step: return False
        for crossing in self.mem.rows("crossings"):
            if crossing.get("last") != step or not crossing.get("n"): continue
            source, _, other = crossing.get("id", "").partition(">")
            if not source.startswith(prev + "@") or other != dest: continue
            try: tile = tuple(map(int, source.partition("@")[2].split(",")))
            except ValueError: continue
            if any(max(abs(tile[i]-tuple(cell)[i]) for i in (0, 1)) <= 1 for cell in row.get("cells", [])): return True
        return False

    def _spatial_goals(self, place, ref):
        kind, _, ident = str(ref or "").partition(":")
        if kind == "thing":
            row = self.mem.get("entities", ident) or next((r for r in self._listed_frontiers(place) if r.get("id") == ident), {})
            if row.get("place") == place: return {tuple(c) for c in row.get("cells", [])} or ({tuple(row["tile"])} if row.get("tile") else set())
        if kind == "exit":
            try: return {tuple(map(int, ident.split(",")))}
            except ValueError: return set()
        if kind == "place": return {tuple(d["tile"]) for e in self._exits(place, {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}) if e.get("dest") == ident for d in e.get("doors", [])}
        return set()

    def _quest_distances(self, place, goals, endpoints=()):
        import heapq
        goals = set(goals)
        if not goals: return {}
        tiles = [r for r in self.mem.rows("tiles") if r.get("place") == place]
        xs = [r["x"] for r in tiles] + [x for x, _ in goals] + [x for x, _ in endpoints]; ys = [r["y"] for r in tiles] + [y for _, y in goals] + [y for _, y in endpoints]
        bounds = min(xs)-1, max(xs)+1, min(ys)-1, max(ys)+1
        static = {mode: _route_context(self.mem, place, min(goals), min(goals), mode)[0] for mode in (True, False)}; occupied = self.occupied(place)
        strict = {True: {}, False: {}}; best = {True: {}, False: {}}; queue = []; serial = 0
        for mode in (True, False):
            for goal in sorted(goals):
                best[mode][goal] = (0, 0); heapq.heappush(queue, (0, 0, not mode, serial, mode, goal)); serial += 1
        while queue:
            cost, unknown, _, _, mode, at = heapq.heappop(queue)
            if best[mode].get(at) != (cost, unknown): continue
            strict[mode][at] = (cost, unknown)
            for direction, (dx, dy) in DIRS.items():
                for count in range(1, max(bounds[1]-bounds[0], bounds[3]-bounds[2]) + 2):
                    prev = at[0]-dx*count, at[1]-dy*count
                    if not (bounds[0] <= prev[0] <= bounds[1] and bounds[2] <= prev[1] <= bounds[3]): break
                    first = prev[0]+dx, prev[1]+dy; outcomes = _outcomes(self.mem, place, first, direction)
                    carried = _carried(outcomes) if sum(outcomes.values()) >= 2 else 0
                    if (count == 1 and carried) or (count > 1 and carried != count): continue
                    goal = at if at in goals else None; source = self.mem.get("tiles", f"{place}@{prev[0]},{prev[1]}") or {}
                    if prev not in goals and (prev in static[mode] or prev in occupied or source.get("floor") is False or (source.get("exit") or {}).get("src") == "observed"): continue
                    if _refuses(self.mem, place, prev, direction, first, goal, occupied, static[mode], bounds, mode): continue
                    cell = self.mem.get("tiles", f"{place}@{at[0]},{at[1]}") or {}; total = sum(outcomes.values())
                    encounter = outcomes.get("encounter", 0) / total if total >= 2 else 0
                    exit_cost = EXIT_COST if goal is None and cell.get("exit") else 0
                    step_cost = (1 if carried or cell.get("floor") is True else UNKNOWN_COST) + encounter * ENCOUNTER_COST + exit_cost
                    score = cost + step_cost, unknown + (cell.get("floor") is not True)
                    if score >= best[mode].get(prev, (float("inf"), float("inf"))): continue
                    best[mode][prev] = score; heapq.heappush(queue, (*score, not mode, serial, mode, prev)); serial += 1
        result = {}
        for at in strict[True].keys() | strict[False].keys():
            result[at] = (strict[True].get(at) or strict[False][at])[0]
        return result
    def _route_tiles(self, place, dirs):
        at, result = tuple(self.pos), []
        for direction in dirs:
            dx, dy = DIRS[direction]; nxt = at[0]+dx, at[1]+dy
            outcomes = _outcomes(self.mem, place, nxt, direction); count = _carried(outcomes) if sum(outcomes.values()) >= 2 else 0
            at = (at[0]+dx*count, at[1]+dy*count) if count else nxt
            result.append(at)
        return result
    def _routes_to(self, place, goals):
        """One route tree per obstacle mode, matching route's strict then relaxed search."""
        import heapq
        goals = set(goals)
        if not goals: return {}
        tiles = [r for r in self.mem.rows("tiles") if r.get("place") == place]
        xs = [self.pos[0], *(r["x"] for r in tiles), *(x for x, _ in goals)]; ys = [self.pos[1], *(r["y"] for r in tiles), *(y for _, y in goals)]
        bounds = min(xs)-1, max(xs)+1, min(ys)-1, max(ys)+1
        static = {mode: _route_context(self.mem, place, self.pos, min(goals), mode)[0] for mode in (True, False)}; occupied = self.occupied(place)
        best = {True: {tuple(self.pos): (0, 0)}, False: {tuple(self.pos): (0, 0)}}
        found = {True: {}, False: {}}; queue = []; serial = 0
        for mode in (True, False): heapq.heappush(queue, (0, 0, not mode, serial, mode, tuple(self.pos), [])); serial += 1
        while queue and (len(found[True]) < len(goals) or len(found[False]) < len(goals)):
            cost, unknown, _, _, mode, at, path = heapq.heappop(queue)
            if best[mode].get(at) != (cost, unknown): continue
            if at in goals:
                found[mode][at] = path
                cell = self.mem.get("tiles", f"{place}@{at[0]},{at[1]}") or {}
                if at in static[mode] or at in occupied or cell.get("floor") is False or (cell.get("exit") or {}).get("src") == "observed": continue
            for direction, (dx, dy) in DIRS.items():
                nxt = at[0]+dx, at[1]+dy
                if _refuses(self.mem, place, at, direction, nxt, nxt if nxt in goals else None, occupied, static[mode], bounds, mode): continue
                outcomes = _outcomes(self.mem, place, nxt, direction); total = sum(outcomes.values()); carry = _carried(outcomes) if total >= 2 else 0
                if carry:
                    landing = at[0]+dx*carry, at[1]+dy*carry; cell = self.mem.get("tiles", f"{place}@{landing[0]},{landing[1]}") or {}
                    if landing in occupied or landing in static[mode] and landing not in goals or cell.get("floor") is False and landing not in goals: continue
                    if not (bounds[0] <= landing[0] <= bounds[1] and bounds[2] <= landing[1] <= bounds[3]): continue
                else: landing = nxt; cell = self.mem.get("tiles", f"{place}@{landing[0]},{landing[1]}") or {}
                score = cost + (1 if carry or cell.get("floor") is True else UNKNOWN_COST) + (outcomes.get("encounter", 0) / total * ENCOUNTER_COST if total >= 2 else 0)
                next_unknown = unknown + (cell.get("floor") is not True)
                if (score, next_unknown) >= best[mode].get(landing, (float("inf"), float("inf"))): continue
                best[mode][landing] = score, next_unknown; serial += 1
                heapq.heappush(queue, (score, next_unknown, not mode, serial, mode, landing, path + [direction]))
        return {goal: found[True].get(goal, found[False].get(goal)) for goal in goals if goal in found[True] or goal in found[False]}
    def _listed_frontiers(self, place):
        rows = [r for r in self.mem.rows("entities") if r.get("place") == place and r.get("kind") == "frontier" and r.get("src") == "map" and r.get("status") == "open"]
        if rows: return rows
        result = []
        walked = [(r["x"], r["y"]) for r in self.mem.rows("tiles") if r.get("place") == place and r.get("floor") is True] or [self.pos]
        regions = _side_regions(self._frontier_cells(place), walked)
        legacy = {}
        if not regions:
            for item in self.explore_dirs(place).values():
                anchor = tuple(item["to"])
                if anchor in self._retired_frontier_cells(place): continue
                legacy[anchor] = item; regions.append({anchor})
        for region in regions:
            cx = sum(x for x, _ in region) / len(region); cy = sum(y for _, y in region) / len(region)
            tile = min(region, key=lambda p: ((p[0]-cx)**2 + (p[1]-cy)**2, p))
            ident = f"frontier:{place}:{tile[0]},{tile[1]}"
            row = {"id": ident, "kind": "frontier", "src": "map", "place": place, "tile": list(tile), "cells": [list(p) for p in sorted(region)], "size": len(region), "side": _frontier_side(region, walked), "letter": _anchor_letter(tile), "status": "open"}
            if tile in legacy: row["_dirs"] = legacy[tile]["dirs"]
            row["name"] = _frontier_name(row); result.append(row)
        return result

    def refresh_regions(self, place, step, span=None):
        """Persist deterministic single-link clusters of settlement anchors."""
        if span is None:
            span = max(self.size[i] // self.tile_px for i in (0, 1)) if self.size and self.tile_px else 10
        entities = [e for e in self.mem.rows("entities") if e.get("place") == place and e.get("state") != "merged" and e.get("status") not in ("gone", "merged") and e.get("src") != "map" and e.get("tile")]
        buildings = [e for e in entities if normalize_kind(e.get("kind")) in ("building", "house")]
        if not buildings:
            return []
        anchors = {(r["x"], r["y"]) for r in self.mem.rows("tiles") if r.get("place") == place and (exit := r.get("exit")) and exit.get("to") and exit["to"] != place}
        anchors.update(tuple(e["tile"]) for e in entities if normalize_kind(e.get("kind")) in ("building", "house") or _is_exit(e) and any(word in str(e.get("name", "")).casefold() for word in ("door", "entrance")))
        groups = []
        for point in sorted(anchors):
            touching = [group for group in groups if any(max(abs(point[0]-x), abs(point[1]-y)) <= span for x, y in group)]
            group = {point}
            for old in touching:
                group.update(old)
                groups.remove(old)
            groups.append(group)
        history = [e for e in self.mem.rows("entities") if e.get("kind") == "region" and e.get("place") == place]
        old = [e for e in history if e.get("state") != "merged"]
        rows = []
        claimed = set()
        for group in sorted(groups, key=min):
            matches = [r for r in old if r["id"] not in claimed and set(map(tuple, r.get("anchors", []))) & group]
            row = min(matches, key=lambda r: int(r["id"].rsplit("-", 1)[-1])) if matches else {}
            ident = row.get("id") or f"region-{max((int(r['id'].rsplit('-', 1)[-1]) for r in history + rows), default=0) + 1}"
            claimed.update(r["id"] for r in matches)
            for merged in matches:
                if merged["id"] != ident:
                    self.mem.upsert("entities", {**merged, "state": "merged", "into": ident})
            xs, ys = [p[0] for p in group], [p[1] for p in group]
            row = {**row, "id": ident, "kind": "region", "src": "map", "place": place, "anchors": [list(p) for p in sorted(group)], "box": [min(xs), min(ys), max(xs), max(ys)], "label": f"settlement {ident.rsplit('-', 1)[-1]}", "minted": row.get("minted", step), "visits": row.get("visits", 0), "first": row.get("first"), "last": row.get("last")}
            if row != self.mem.get("entities", ident):
                self.mem.upsert("entities", row)
            rows.append(row)
        return rows

    def update_region(self, place, step, span=None):
        rows = self.refresh_regions(place, step, span)
        current = self.region.get("id") if isinstance(self.region, dict) and self.region.get("place") == place else self.region if not isinstance(self.region, dict) else None
        if span is None:
            span = max(self.size[i] // self.tile_px for i in (0, 1)) if self.size and self.tile_px else 10
        self.region = next((r for r in rows if (r["id"] == current and r["box"][0]-span//2-2 <= self.pos[0] <= r["box"][2]+span//2+2 and r["box"][1]-span//2-2 <= self.pos[1] <= r["box"][3]+span//2+2) or (r["box"][0]-span//2 <= self.pos[0] <= r["box"][2]+span//2 and r["box"][1]-span//2 <= self.pos[1] <= r["box"][3]+span//2)), None)
        return rows, self.region

    def _nearest_region(self, place):
        regions = [r for r in self.mem.rows("entities") if r.get("kind") == "region" and r.get("place") == place and r.get("state") != "merged"]
        current = self.region if isinstance(self.region, dict) and self.region.get("place") == place else None
        nearest = current or min(regions, key=lambda r: (max(r["box"][0]-self.pos[0], 0, self.pos[0]-r["box"][2]) + max(r["box"][1]-self.pos[1], 0, self.pos[1]-r["box"][3]), r["id"])) if regions else None
        return regions, nearest

    def _explored_line(self, place, region=None, span=None):
        tiles = [r for r in self.mem.rows("tiles") if r.get("place") == place and r.get("floor") is True]
        if span is None: span = max(self.size[i] // self.tile_px for i in (0, 1)) if self.size and self.tile_px else 10
        fronts = self._listed_frontiers(place)
        resolved = [r for r in self.mem.rows("entities") if r.get("place") == place and r.get("kind") == "frontier" and r.get("src") == "map" and r.get("status") == "resolved"]
        blocked = {(r["x"] + DIRS[d][0], r["y"] + DIRS[d][1]) for r in self.mem.rows("tiles") if r.get("place") == place for d in r.get("blocked", []) if d in DIRS}
        parts = []
        _, nearest_region = self._nearest_region(place)
        box = nearest_region.get("box") if nearest_region else None
        center = ((box[0]+box[2])/2, (box[1]+box[3])/2) if box else self.pos
        for side, outward, axis, nearest in (("north", lambda t: t[1] < center[1], 1, min), ("east", lambda t: t[0] > center[0], 0, max), ("south", lambda t: t[1] > center[1], 1, max), ("west", lambda t: t[0] < center[0], 0, min)):
            walked = [r for r in tiles if outward((r["x"], r["y"]))]
            extent = nearest(r["x"] if axis == 0 else r["y"] for r in walked) if walked else None
            text = f"{side} walked to {'xy'[axis]}={extent}" if walked else f"{side} never walked"
            if box and extent is not None:
                past = {"north": box[1] - extent, "east": extent - box[2], "south": extent - box[3], "west": box[0] - extent}[side]
                if past >= span and nearest_region: text += f" ({past} past {nearest_region['label']})"
            side_fronts = [f for f in fronts if str(f.get("side", "")).startswith(side)]
            cells = {tuple(c) for f in side_fronts for c in f.get("cells", [f.get("tile")]) if c}
            wall_cells = cells | {tuple(c) for f in resolved if str(f.get("side", "")).startswith(side) for c in f.get("cells", [f.get("tile")]) if c}
            if side_fronts:
                unseen = sum(f.get("size", len(f.get("cells", []))) for f in side_fronts)
                text += f", {len(side_fronts)} frontier{'s' if len(side_fronts) != 1 else ''} ({unseen} unseen)"
            if wall_cells and wall_cells <= blocked: text += ", walled"
            parts.append(text)
        line = "Explored: " + "; ".join(parts)
        if len(line) <= 200: return line
        compact = [re.sub(r", (\d+) frontiers? \((\d+) unseen\)", r", \1F/\2 unseen", part).replace(", walled", ", wall") for part in parts]
        return "Explored: " + "; ".join(compact)

    def view(self, goal_text, place, fails=None):
        # one screen width is the cap; wider built-up areas need per-place scale.
        span = max(self.size[i] // self.tile_px for i in (0, 1)) if self.size and self.tile_px else 10
        live ={p["id"] for p in self.mem.rows("places") if p.get("state") != "merged" and p.get("screen") == "world"}  # navigable places only: the run-start place never lists
        populated = {r.get("place") for r in self.mem.rows("tiles")} | {e.get("place") for e in self.mem.rows("entities")}
        places = [p for p in self.mem.rows("places") if p.get("id") in live and (p.get("visits") or p["id"] in populated)]
        def exit_text(x, far=None):  # by _exits status: verified "head -> place used N×" + what lies beyond; refuted: its label; else a guess
            if x["status"] == "refuted":
                if x["reason"] and not x["reason"].startswith("walked into "): return f"not an exit: {x['head']} ({x['reason']})"
                walks = [r for r in self.mem.rows("relations") if r.get("s") == x["ident"] and r.get("p") == "does_nothing" and r.get("state") == "refuted"]
                ev = [s for r in walks for s in (r.get("ev") or [])]
                count = max([self._refuted(place, x["tile"])] + [r.get("con", 0) for r in walks])
                return f"not an exit: {x['head']} (walked into {count}×" + (f", steps {min(ev)}–{max(ev)}" if ev else "") + ")"
            to = f" -> {self.place_label(x['dest'])}" if x["dest"] else ""
            if x["status"] == "verified": return f"{x['head']}{to} used {x['uses']}×{_beyond_suffix(far)}"
            possible_to = f" → {self.place_label(x['dest'])}" if x["dest"] else ""
            return f"{x['head']}{possible_to}: possible exit, unverified (never crossed)"
        goal = str(goal_text or "").casefold()
        promoted = [e["id"] for e in self.mem.rows("entities") if e.get("place") in live and e.get("name")
                    and _base(e["name"]) in goal]
        self._promote(promoted)
        label = self.place_label(place) + self._spot_text(place.partition(":")[2] if place.startswith("place:") else place)
        tier = lambda e: e.get("tier", "interest" if normalize_kind(e.get("kind")) in ACTOR_KINDS else "transient" if normalize_kind(e.get("kind")) in TRANSIENT else "landmark")
        tiles = [r for r in self.mem.rows("tiles") if r.get("place") == place]
        seen = self.mem.get("seen", place) or {"cells": []}
        seen_cells = set(seen.get("cells", []))
        edges = frontier(self.mem, place)
        unseen_cells = unexplored(self.mem, place)
        walked = sum(r.get("floor") is True for r in tiles)
        here = f"Here: {label} ({self.pos[0]},{self.pos[1]})  map: {walked} walked, {len(seen_cells)} seen, {len(edges)} untried edges ({len(unseen_cells)} unseen cells)" + (f", {past} unseen cells past open screen edges" if (past := len(open_cells(self.mem, place))) else "")
        regions, nearest = self._nearest_region(place)
        current = self.region if isinstance(self.region, dict) and self.region.get("place") == place else None
        if current:
            here += f", in {current['label']} (first entered step {current.get('first')}, visit {current.get('visits', 1)})"
        elif nearest:
            x0, y0, x1, y1 = nearest["box"]
            outside = {"north": y0-self.pos[1], "east": self.pos[0]-x1, "south": self.pos[1]-y1, "west": x0-self.pos[0]}
            side = max(outside, key=outside.get)
            here += f", open ground {max(0, outside[side])} tiles {side} of {nearest['label']}"
        lines = [here]
        if regions:
            place_row = self.mem.get("places", place) or {}
            place_labels = {self.place_label(place), str(place_row.get("name") or ""), str(place_row.get("called") or "")}
            texts = [t for t in getattr(self, "view_texts", []) if (t.get("place") == place if t.get("place") is not None else t.get("where") in place_labels) and isinstance(t.get("at"), (list, tuple)) and len(t["at"]) == 2]
            descriptions = []
            for region in regions:
                x0, y0, x1, y1 = region["box"]
                margin = span // 2
                keys = [t["key"] for t in sorted(texts, key=lambda t: t.get("step", 0), reverse=True)
                        if x0-margin <= t["at"][0] <= x1+margin and y0-margin <= t["at"][1] <= y1+margin][:3]
                center = (round((x0+x1)/2), round((y0+y1)/2))
                descriptions.append(f"{region['label']} around {center}, visited {region.get('visits', 0)}×, texts here: {', '.join(keys) or 'none'}")
        lines.append(self._explored_line(place, nearest, span))
        if regions: lines.append("Regions: " + "; ".join(descriptions))

        x0, y0 = self.pos[0] - MAP_W // 2, self.pos[1] - MAP_H // 2
        x1, y1 = x0 + MAP_W - 1, y0 + MAP_H - 1
        cells = {(r["x"], r["y"]): r for r in tiles}
        eligible = lambda e: e.get("state") != "merged" and e.get("status", "remembered") not in ("gone", "merged") and not (
            e.get("src") == "model" and not e.get("tile") and not e.get("seen", 0))
        current_entities = [e for e in self.mem.rows("entities") if e.get("place") == place and e.get("src") != "map"
                            and tier(e) == "interest" and eligible(e)]
        entities = [e for e in self.mem.rows("entities") if e.get("place") == place and e.get("src") != "map" and e.get("tile")
                    and eligible(e) and tier(e) in ("interest", "landmark")]
        landmarks = sorted((e for e in entities if tier(e) == "landmark"), key=lambda e: (-e.get("seen", 0), e["id"]))[:LANDMARKS_PER_PLACE]
        entities = [e for e in entities if tier(e) == "interest"] + landmarks
        entities = [e for e in entities if not (_is_exit(e) and self._refuted(place, e.get("tile")) > 0)]
        grouped = {}
        for e in entities:
            grouped.setdefault(_base(e.get("name", e["id"])), []).append(e)
        current_groups = {}
        for e in current_entities:
            current_groups.setdefault(_base(e.get("name", e["id"])), []).append(e)
        status_rank = {"seen": 3, "remembered": 2, "stale": 1}
        entities = []
        for base, group in sorted(grouped.items()):
            members = group + [e for e in current_groups.get(base, ()) if e["id"] not in {r["id"] for r in group}]
            nearest = min(group, key=lambda e: (sum(abs(e["tile"][i] - self.pos[i]) for i in (0, 1)), e["id"]))
            best = max(members, key=lambda e: (status_rank.get(e.get("status", "remembered"), 0), e.get("last", 0), e["id"]))
            entities.append({**nearest, "name": base if len(members) > 1 else nearest.get("name", nearest["id"]),
                             "status": best.get("status", "remembered"), "last": best.get("last", 0),
                             "_members": members})
        entities.sort(key=lambda e: (tier(e) != "interest", e["id"]))
        exit_rows = self._exits(place, live)
        def owner(e):  # the _exits record an exit-kind thing belongs to: same ident, else its tile within Chebyshev 1
            if not _is_exit(e): return None
            return next((x for x in exit_rows if x["ident"] == e["id"] or x["tile"] and e.get("tile")
                         and max(abs(x["tile"][0] - e["tile"][0]), abs(x["tile"][1] - e["tile"][1])) <= 1), None)
        symbols = "ABCDGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwyz0123456789"
        marks, legend, legend_refs, legend_lines, shown = {}, [], {}, {}, set()
        old_letters = self.legend if self.legend_place == place else {}
        candidates, claimed_exits, used_symbols = [], {}, set()
        for e in (e for e in entities if x0 <= e["tile"][0] <= x1 and y0 <= e["tile"][1] <= y1):
            rec = owner(e)
            if rec and id(rec) in claimed_exits:
                claimed_exits[id(rec)][3].update(member["id"] for member in e["_members"])
                continue
            refs = {f"thing:{member['id']}" for member in e["_members"]}
            refs.add(f"thing:{(rec or {}).get('ident') or e['id']}")
            symbol = next((letter for letter, ref in old_letters.items() if ref in refs and letter in symbols and letter not in used_symbols), None)
            if symbol: used_symbols.add(symbol)
            candidate = [e, rec, symbol, {member["id"] for member in e["_members"]}]
            candidates.append(candidate)
            if rec: claimed_exits[id(rec)] = candidate
        mapped = set()
        for e, rec, symbol, members in candidates:
            if tuple(e["tile"]) in marks: continue
            if rec and id(rec) in shown: continue  # one exit, one legend line: its other things are not listed again
            if rec: shown.add(id(rec))
            if symbol is None: symbol = next((letter for letter in symbols if letter not in used_symbols), None)
            if symbol is None: break
            used_symbols.add(symbol); marks[tuple(e["tile"])] = symbol
            mapped.update(members)
            status = e.get("status", "remembered")
            last = f"last seen {tuple(e['tile'])} step {e.get('last', 0)}; may have moved" if status == "stale" else f"{status} step {e.get('last', 0)}"
            count = len(e["_members"])
            named = next((member for member in e["_members"] if member.get("called")), e)
            name = rec["head"] if rec else self._shown(named, e["name"]) + (f" ×{count}" if count > 1 else "")
            nearest = f" (nearest {tuple(e['tile'])})" if count > 1 else ""
            legend_line = f"{'Thing' if tier(e) == 'interest' else 'Landmark'} {symbol} {name} {tuple(e['tile'])} {normalize_kind(e.get('kind'))} {last}{nearest}{self._notes(e['id'])}"
            legend.append(legend_line)
            legend_refs[symbol] = f"thing:{(rec or {}).get('ident') or e['id']}"
            legend_lines[symbol] = legend_line
        has_look_wall = False
        grid_start = len(lines)
        for y in range(y0, y1 + 1):
            row = []
            for x in range(x0, x1 + 1):
                tile = cells.get((x, y), {})
                glyph = "@" if (x, y) == tuple(self.pos) else "E" if tile.get("exit") else None
                if glyph is None:
                    for d, (dx, dy) in DIRS.items():
                        source = cells.get((x - dx, y - dy), {})
                        if d in source.get("blocked", []):
                            glyph = "#"; break
                if glyph is None:
                    look = self.mem.get("looks", f"{place}@{x},{y}"); store = getattr(self.mem, "looks", None); learned = store.says(look["look"]) if look and store else None
                    if tile.get("floor") is not True and learned == "wall": glyph = "x"; has_look_wall = True
                    else: glyph = "." if tile.get("floor") is True else "," if f"{x},{y}" in seen_cells else " "
                row.append(glyph)
            lines.append("".join(row))
        lines.append("Map: . walked, , seen, x looks like a wall, # blocked side, E exit already used, @ you; letters mark things and landmarks (kind exit = seen, not yet used)" if has_look_wall else "Map: . walked, , seen, # blocked side, E exit already used, @ you; letters mark things and landmarks (kind exit = seen, not yet used)")
        current_facts = []
        far = self.beyond(place)  # no screen things here; view's live set is navigable places, so a through exit missing from the table prints nothing
        for e in exit_rows:  # beyond suffix on this place's exits only; other places' exits show status alone
            current_facts.append(f"Exit ({e['tile'][0]},{e['tile'][1]}) {exit_text(e, far['exits'].get(e['tile']))}")
        through = [e["head"] for e in exit_rows if e["tile"] == far["through"]] if far["dead_end"] else []
        if through: current_facts.append(f"Everything unexplored from here is through: {through[0]}")
        here = {e["id"] for e in self.mem.rows("entities") if e.get("place") == place} | set(self.entity_ids.values())
        refuted = {}  # most recent first; a thing's first 'not working' note only
        for r in sorted((r for r in self.mem.rows("relations") if r.get("p") == "does_nothing" and r.get("state") == "refuted" and r.get("s") in here), key=lambda r: -r.get("step", 0)):
            note = [n for n in self._notes(r["s"]).split("; ") if n.startswith("not working")]
            if note: refuted.setdefault(r["s"], note[0])
        if refuted: current_facts.append("Don't believe: " + "; ".join(f"{(self.mem.get('entities', s) or {}).get('name', s)} ({n})" for s, n in list(refuted.items())[:2]))
        current_detail = []
        for base, group in sorted(current_groups.items()):
            if any(e["id"] in mapped for e in group): continue
            best = max(group, key=lambda e: (status_rank.get(e.get("status", "remembered"), 0), e.get("last", 0), e["id"]))
            tile_rows = [e for e in group if e.get("tile")]
            nearest = min(tile_rows, key=lambda e: (sum(abs(e["tile"][i] - self.pos[i]) for i in (0, 1)), e["id"])) if tile_rows else None
            tile = tuple(nearest["tile"]) if nearest else "?"
            status = best.get("status", "remembered")
            if len(group) > 1:
                current_detail.append(f"Thing: {self._shown(best, base)} ×{len(group)} {status} (nearest {tile})")
            else:
                last = f"last seen {tile} step {best.get('last', 0)}; may have moved" if status == "stale" else f"{status} step {best.get('last', 0)}"
                current_detail.append(f"Thing: {self._shown(best, best.get('name', best['id']))} {tile} {normalize_kind(best.get('kind'))} {last}{self._notes(best['id'])}")

        paths = self._paths(place)
        words = {w.strip(".,!?;:()[]{}\"'") for w in goal.split() if w.strip(".,!?;:()[]{}\"'")}
        others = sorted((p for p in places if p["id"] != place), key=lambda p: (
            len(paths.get(p["id"], ())) if p["id"] in paths else 10**9,
            -len(words & {w.strip(".,!?;:()[]{}\"'") for w in " ".join(map(str, [p.get("name", ""), *p.get("aliases", []), *(e.get("name", "") for e in self.mem.rows("entities") if e.get("place") == p["id"] and tier(e) == "interest")])).casefold().split()}),
            -p.get("last", p.get("visits", 0)), p["id"]))
        place_headers, place_things = {}, {}
        for other in others:
            pid = other["id"]
            aliases = other.get("aliases", [])
            other_label = self.place_label(pid)
            same = {other_label.casefold(), str(place_name(other) or "").casefold()}
            redundant = all(str(a).casefold() in same for a in aliases)
            header = [f"Place: {other_label}" + (f" aliases: {', '.join(map(str, aliases))}" if aliases and not redundant else "")]
            header.extend(f"  Exit {exit_text(e)}" for e in self._exits(pid, live))
            place_headers[pid] = header
            other_edges = frontier(self.mem, pid)
            other_unseen = len(unexplored(self.mem, pid))
            groups = {}
            for e in self.mem.rows("entities"):
                if e.get("place") == pid and e.get("src") != "map" and tier(e) == "interest" and eligible(e):
                    groups.setdefault(_base(e.get("name", e["id"])), []).append(e)
            rendered = []
            for base, group in sorted(groups.items()):
                best = max(group, key=lambda e: (status_rank.get(e.get("status", "remembered"), 0), e.get("last", 0), e["id"]))
                tile_rows = [e for e in group if e.get("tile")]
                nearest = min(tile_rows, key=lambda e: (sum(abs(e["tile"][i] - self.pos[i]) for i in (0, 1)), e["id"])) if tile_rows else None
                named = next((e for e in group if e.get("called")), best)
                if len(group) > 1:
                    rendered.append(f"  Thing: {self._shown(named, base)} ×{len(group)} {best.get('status', 'remembered')} (nearest {tuple(nearest['tile']) if nearest else '?'})")
                else:
                    status = best.get("status", "remembered")
                    fact = f"last seen {tuple(best['tile']) if best.get('tile') else '?'} step {best.get('last', 0)}; may have moved" if status == "stale" else status
                    rendered.append(f"  Thing: {self._shown(best, best.get('name', best['id']))} {fact}{self._notes(best['id'])}")
            place_things[pid] = [*rendered, f"  Edges: {len(other_edges)} untried ({other_unseen} into unseen)"]

        # the local legend resolves every drawn letter; raise the cap only if real maps outgrow it.
        output = []
        grid_indexes = {}
        for i, line in enumerate(lines):
            if len("\n".join((*output, line))) <= VIEW_TOKENS * 4:
                if grid_start <= i < grid_start + MAP_H: grid_indexes[i - grid_start] = len(output)
                output.append(line)
        fronts = self._listed_frontiers(place)
        frontier_cells = {tuple(cell) for row in fronts for cell in row.get("cells", [])}
        paths = self._routes_to(place, frontier_cells) if fronts else {}
        ranked = []
        for row in fronts:
            choices = [(len(path), cell) for cell in map(tuple, row.get("cells", [])) if (path := paths.get(cell)) is not None]
            if choices:
                steps, cell = min(choices)
                ranked.append((steps, row["id"], row, cell))
        ranked.sort()
        focus = str(getattr(self, "focus_target", "")).partition(":")[2]
        target = next((row for row in fronts if row.get("id") == focus), None) if focus else None
        listed = [target] if target else []
        chosen = {target["id"] for target in listed}
        sides = ("north edge", "south edge", "east edge", "west edge")
        represented = {target.get("side")} if target and target.get("side") in sides else set()
        boundaries = [next((item for item in ranked if item[2].get("side") == side and item[2]["id"] not in chosen), None) for side in sides if side not in represented]
        boundaries = sorted((item for item in boundaries if item), key=lambda item: (item[0], item[1]))
        for _, _, row, _ in boundaries:
            if len(listed) == 4: break
            listed.append(row); chosen.add(row["id"]); represented.add(row.get("side"))
        for _, _, row, _ in ranked:
            if len(listed) == 4: break
            if row["id"] not in chosen: listed.append(row); chosen.add(row["id"])
        focus_id = target["id"] if target else None
        remaining = [row for row in listed if row["id"] != focus_id]
        remaining.sort(key=lambda row: bool((fails or {}).get(fail_key(place, "approach", "unexplored", (), f"explore:{place}:{row['id']}"))))
        listed = ([target] if focus_id and target in listed else []) + remaining
        walked_rows = {(r["x"], r["y"]): r for r in self.mem.rows("tiles") if r.get("place") == place and r.get("floor") is True}
        texts = getattr(self, "view_texts", [])
        place_row = self.mem.get("places", place) or {}
        place_labels = {self.place_label(place), str(place_row.get("name") or ""), str(place_row.get("called") or "")}
        menu_steps = {t.get("step") for t in texts if "(you chose" in str(t.get("text", ""))}  # the loop's own mark of a menu exchange (battles, shops): not directions
        heard = {row["id"]: [] for row in listed}
        for text in reversed(texts):  # latest first
            at = text.get("at"); value = str(text.get("text", ""))
            if (text.get("place") != place if text.get("place") is not None else text.get("where") not in place_labels) or text.get("step") in menu_steps or not isinstance(at, (list, tuple)) or len(at) != 2 or not value: continue
            distances = [(min(max(abs(at[i]-cell[i]) for i in (0, 1)) for cell in row.get("cells", [])), row["letter"], row["id"]) for row in listed if row.get("cells")]
            if distances:
                distance, _, owner = min(distances)
                key = text.get("key") or value[:40]
                if distance <= span and key not in heard[owner]: heard[owner].append(key)
        for row in listed:
            cells = [tuple(cell) for cell in row.get("cells", [])]
            checked = []
            for entity in self.mem.rows("entities"):
                if entity.get("place") != place or entity.get("src") == "map" or entity.get("state") == "merged" or entity.get("status") in ("gone", "merged") or not entity.get("tile") or not entity.get("name"): continue
                history = self.history(f"thing:{entity['id']}", place)
                if history.get("checked") is None: continue
                distance = min(max(abs(entity["tile"][i]-cell[i]) for i in (0, 1)) for cell in cells) if cells else 10**6
                if distance <= 3: checked.append((distance, entity["name"]))
            checked_names = list(dict.fromkeys(name for _, name in sorted(checked)))[:1]
            found = next((item for item in ranked if item[2]["id"] == row["id"]), None)
            steps, cell = (found[0], found[3]) if found else ("?", tuple(row["tile"]))
            line = f"Frontier {row['letter']} {row['side']} ({row['size']} unseen) at {cell}, {steps} steps"
            hit = (fails or {}).get(fail_key(place, "approach", "unexplored", (), f"explore:{place}:{row['id']}"))
            if hit: line += f"; tried {hit.get('n', 0)}× ({hit.get('why', '')})"
            else: line += "; no failed tries"
            walled, tried = _approaches(walked_rows, cells, row.get("side"), span // 2 + 1)
            if tried: line += f"; {walled} of {tried} approaches walled"
            if checked_names: line += f"; checked: {checked_names[0]}"
            if heard[row["id"]]: line += f"; heard: {', '.join(heard[row['id']][:3])}"
            line = line[:140]
            if len("\n".join((*output, line))) <= VIEW_TOKENS * 4: output.append(line)
        def add_detail_bundle(label, detail):
            if not detail or len("\n".join((*output, label, detail[0]))) > VIEW_TOKENS * 4: return
            output.extend((label, detail[0]))
            for line in detail[1:]:
                if len("\n".join((*output, line))) <= VIEW_TOKENS * 4: output.append(line)
        texts = getattr(self, "view_texts", [])
        place_row = self.mem.get("places", place) or {}
        heard_place_labels = {self.place_label(place), str(place_row.get("name") or ""), str(place_row.get("called") or "")}
        live_called = {str(e.get("called", "")).casefold() for e in self.mem.rows("entities")
                       if e.get("place") == place and e.get("called") and e.get("state") != "merged" and e.get("status") not in ("gone", "merged")}
        speakers = {}
        for text in sorted(enumerate(texts), key=lambda item: (item[1].get("step", 0), item[0]), reverse=True):
            row = text[1]
            in_place = row.get("place") == place if row.get("place") else row.get("where") in heard_place_labels
            speaker = str(row.get("speaker") or "").strip()
            key = row.get("key")
            if in_place and re.fullmatch(r"[A-Za-z]{3,}", speaker) and speaker.casefold() not in live_called and key:
                keys = speakers.setdefault(speaker, [])
                if key not in keys and len(keys) < 3: keys.append(key)
        heard_here = "Heard here, on no thing yet: " + ", ".join(f"{speaker} ({', '.join(keys)})" for speaker, keys in list(speakers.items())[:4]) if speakers else None
        add_detail_bundle(f"Things here: {label}", [*legend, *([heard_here] if heard_here else []), *current_detail])
        for line in current_facts:
            if len("\n".join((*output, line))) <= VIEW_TOKENS * 4: output.append(line)
        included = set()
        for other in others:
            pid = other["id"]
            candidate = "\n".join((*output, *place_headers[pid]))
            if len(candidate) <= VIEW_TOKENS * 4:
                output.extend(place_headers[pid]); included.add(pid)
        for other in others:
            pid = other["id"]
            if pid in included: add_detail_bundle(f"Things: {self.place_label(pid)}", place_things[pid])

        flags = list(getattr(self, "view_flags", ()))
        if self._travelled and self._travelled.status != "done": flags.append(f"travel: {self._travelled.reason}")
        for ident, hud in self._hud.items():
            row = self.mem.get("entities", ident)
            if hud["changed"] is not None and row and row.get("place") == place: flags.append(f"HUD {row['name']} changed at step {hud['changed']}")
        for line in (f"Flag: {flag}" for flag in dict.fromkeys(flags)):
            if len("\n".join((*output, line))) <= VIEW_TOKENS * 4: output.append(line)
        self.legend = {symbol: ref for symbol, ref in legend_refs.items() if legend_lines[symbol] in output}
        self.legend_place = place
        for y, index in grid_indexes.items():
            output[index] = "".join(symbol if c not in "@E" and (symbol := marks.get((x0 + x, y0 + y))) in self.legend else c for x, c in enumerate(output[index]))
        return "\n".join(output)
    def _tile(self, ident):
        tile = (self.entity_tiles.get(ident) or (self.mem.get("entities", ident) or {}).get("tile")) if ident else None
        return tuple(tile) if tile else None
    def options(self, per, place, fails, step, inputs=(), targets=()):
        """What can be done now, from the situation only. Pure: writes nothing, asks no model, never removes or hides an option for its history.
        Modal choices stay in their existing order. Navigable rows are exits, actors, things, explore directions, places, then free buttons."""
        ents, modal, fails = per.get("entities", []), per.get("screen") != "world", fails or {}
        live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
        focus_target = self.canon(getattr(self, "focus_target", None))
        frontier_rows = self._listed_frontiers(place) if not modal else []
        frontier_by_id = {r["id"]: r for r in frontier_rows}
        spatial_goals = self._spatial_goals(place, focus_target)
        frontier_cells = {tuple(cell) for row in frontier_rows for cell in row.get("cells", [])}
        quest_distances = self._quest_distances(place, spatial_goals, frontier_cells) if not modal and spatial_goals else {}
        def thing_ref(ident): return f"thing:{ident}" if ident else None
        def option(tool, label, action, verb=None, target=None, ref=None, ident=None, door=None, note=None, push=None, route_hint=None, intent_key=None):
            ref = ref or thing_ref(ident)
            key = intent_key or (fail_key(place, verb, target, inputs, f"{ref}>{push}" if push else ref) if verb and target is not None else None)
            hit = fails.get(key) if key else None
            history = self.history(ref, place) if ref else {}
            notes = []
            if note: notes.append(note)
            for dest in self.leads_to(ref) if ref else ():
                ident = dest.split(":", 1)[1]
                uses = sum(r.get("sup", 0) for r in self.mem.rows("relations")
                           if r.get("p") == "leads_to" and r.get("src") == "observed" and r.get("state") == "live"
                           and self.canon(f"thing:{r.get('s')}") == self.canon(ref)
                           and self.canon(f"place:{r.get('o')}") == dest)
                notes.append(f"leads to {self.place_label(ident)} {uses}×")
            if hit: notes.append(f"{hit.get('why', '')} {hit.get('n', 0)}× (last step {hit.get('step', 0)})")
            reach_place, reach_tile = ((self.mem.get("entities", ident) or {}).get("place") or place, self._tile(ident)) if ident else (place, None)
            if ref and ref.startswith("exit:"):
                try: reach_tile = tuple(map(int, ref.partition(":")[2].split(",")))
                except ValueError: pass
            elif ref and ref.startswith("place:") and (found := self.resolve(ref, per, place)):
                reach_place, reach_tile = found["place"], found.get("tile")
            if reach_tile and (reach := self.mem.get("reach", f"{reach_place}@{reach_tile[0]},{reach_tile[1]}")) and reach.get("n", 0):
                at = reach.get("at", [0, 0]); notes.append(f"not reached: stopped at ({at[0]},{at[1]}) {reach['n']}× (last step {reach.get('last', 0)})")
            if history.get("talked"):
                talked = history["talked"]
                spoken = str(talked.get("text") or "")[:60]
                notes.append(f"talked step {max(talked.get('steps') or [0])}: \"{spoken}\"")
            elif history.get("checked") is not None:
                ident = str(ref or "").partition(":")[2]
                said = max((r for r in self.mem.rows("relations") if r.get("s") == ident and r.get("p") == "says"), key=lambda r: r.get("step", 0), default={})
                notes.append(f"checked step {said.get('step', 0)}: {str(history['checked'] or 'nothing')[:60]}")
            end_tile = tuple(door["tile"]) if door and door.get("tile") else reach_tile
            if route_hint is not None and route_hint:
                end_tile = self._route_tiles(place, route_hint)[-1]
            elif route_hint is None and ref and ref.startswith("thing:"):
                entity = self.mem.get("entities", ref.partition(":")[2]) or {}
                if entity.get("kind") == "frontier" and entity.get("cells"):
                    paths = [(route(self.mem, place, self.pos, tuple(c), occupied=self.occupied(place)), tuple(c)) for c in entity["cells"]]
                    paths = [(p, c) for p, c in paths if p is not None]
                    if paths: end_tile = min(paths, key=lambda item: (len(item[0]), item[1]))[1]
            if not modal and end_tile and reach_place == place:
                path = route_hint if route_hint is not None else route(self.mem, place, self.pos, tuple(end_tile), occupied=self.occupied(place))
                if path:
                    walked_cells = self._route_tiles(place, path)
                    k = sum((self.mem.get("tiles", f"{place}@{p[0]},{p[1]}") or {}).get("walks", int((self.mem.get("tiles", f"{place}@{p[0]},{p[1]}") or {}).get("floor") is True)) > 0 for p in walked_cells)
                    if len(walked_cells) >= 4 and k * 2 >= len(walked_cells): notes.append(f"{k} of {len(walked_cells)} steps over walked ground")
                    here_distance, end_distance = quest_distances.get(tuple(self.pos)), quest_distances.get(tuple(end_tile))
                    if here_distance is not None and end_distance is not None and here_distance != end_distance:
                        notes.append(f"{'toward' if end_distance < here_distance else 'away from'} {self.label(focus_target)} ({round(here_distance)} → {round(end_distance)})")
            continuing_ground = history.get("reason") == "ground continues beyond it"
            state = "failed" if hit or history.get("status") == "refuted" and not continuing_ground else "worked" if history.get("talked") or history.get("checked") is not None or history.get("uses", 0) else "new"
            return {"tool": tool, "label": label, "action": action, "notes": notes, "intent_key": key,
                    "exit": door, "ref": ref, "state": state}
        def free(label):
            hits = sorted(((f.get("step", 0), k, f) for k, f in fails.items() if k.startswith(f"{place}|") and str(f.get("act", "")).startswith("buttons ")), key=lambda t: (-t[0], t[1]))
            row = option("buttons", label, None)
            tile = self.mem.get("tiles", f"{place}@{self.pos[0]},{self.pos[1]}") or {}
            blocked = ", ".join(d for d in DIRS if d in tile.get("blocked", [])) or "none"
            failed = ", ".join(f"{f['act'][len('buttons '):]} x{f['n']}" for _, _, f in hits[:4])
            row["notes"] = [f"blocked directions: {blocked}"] + ([f"failed here: {failed}"] if failed else [])
            if self.no_response: row["notes"].append(f"your last {self.no_response} presses changed nothing on screen")
            row["state"] = "new"
            return row
        free_label = "free buttons" + (f": {', '.join(inputs)}" if inputs else "")
        if modal:
            choices = [(i, e) for i, e in enumerate(ents) if e.get("name") and e.get("selectable") is True and normalize_kind(e.get("kind")) not in FURNITURE | TYPING]
            screen = self.mem.get("screens", self.mem.screen_id(per)) or {}
            rows = []
            for i, e in sorted(choices, key=lambda ie: _yx(ie[1].get("at"), ie[1]["name"])):
                row = option("select", f"select {e['name']}", {"thing": i, "verb": "select"}, "select", e["name"], thing_ref(self.entity_ids.get(i)))
                if (replies := screen.get("replies", {}).get(e["name"])): row["notes"].append(f'chosen step {replies[-1]["step"]}: "{replies[-1]["text"]}"')
                rows.append(row)
                # two-level paths only; deeper chains when a game needs them.
                next_id = screen.get("next", {}).get(e["name"])
                next_screen = self.mem.get("screens", next_id) if next_id else None
                chosen = max((step for step in (next_screen or {}).get("selected", {}).values() if step > screen.get("next_step", {}).get(e["name"], 0)), default=0)
                second = next((item for item, step in (next_screen or {}).get("selected", {}).items() if step == chosen), None)
                if second and (snapshot := screen.get("next_snapshot", {}).get(e["name"])):
                    path = {"second": second, "screen": next_id, "screen_kind": next_screen["screen"], "targets": next_screen.get("targets", []), "snapshot": snapshot, "step": chosen}
                    rows.append(option("select", f"select {e['name']} › {second} (as at step {chosen})", {"thing": i, "verb": "select", "path": path}, "select", e["name"], thing_ref(self.entity_ids.get(i)), note=f"then select {second}"))
            rows += [option("advance", "advance", {"verb": "advance"}, "advance", "", "modal:advance"), option("cancel", "cancel", {"verb": "cancel"}, "cancel", "", "modal:cancel")]
            if any(normalize_kind(e.get("kind")) in TYPING for e in ents):
                rows.append(option("type", "type text into the field", {"verb": "type"}, "type", "", "modal:type"))
                rows[-1]["notes"].append("typing costs about 3 presses per letter")
            rows.append(free(free_label))
        else:
            on = set(self.entity_ids.get(i) for i in range(len(ents))) - {None}
            exits, actors, things, remembered, explores, places = [], [], [], [], [], []
            exit_things = [(i, e, self.entity_ids.get(i)) for i, e in enumerate(ents) if e.get("name") and _is_exit(e)]
            player_at = next((e.get("at") for e in ents if e.get("kind", "").lower() == "player"), None)
            beyond = self.beyond(place, exit_things)
            for x in self._exits(place, live, exit_things):
                dest = x["dest"]
                under = x["idx"] is not None and self.size is not None and on_player(ents[x["idx"]].get("at"), player_at, self.size, self.tile_px)  # approach's own refusal test: cross by the verified push, else nothing to offer
                if x["idx"] is not None and not under: action, tool, target = {"thing": x["idx"], "verb": "approach"}, "approach", x["name"]
                elif dest: action, tool, target = {"go_to": f"place:{dest}"}, "go_to", x["name"] or self.place_label(dest)  # the verified tile + push
                else: action, tool, target = {"go_to": exit_ref(x)}, "go_to", x["name"] or self.label(exit_ref(x), place)
                tiles = sorted(tuple(d["tile"]) for d in x["doors"])
                ref = exit_ref(x)
                history = self.history(ref, place)
                suffix = _beyond_suffix(beyond["exits"].get(x["tile"]))
                if x["reason"] == "ground continues beyond it": note = "open ground continues beyond it (not a door)"
                elif x["status"] == "refuted": note = x["reason"]
                elif x["option_status"] == "verified": note = f"crossed {history['uses']}× → {self.place_label(history['dest'])}{suffix}"
                else: note = "exit, never crossed"
                if not x["dir"] and x["option_status"] != "refuted":
                    wall = x.get("placement"); here = (self.mem.get("tiles", f"{place}@{x['tile'][0]},{x['tile'][1]}") or {}) if x["tile"] else {}
                    untried = push_dirs(self.mem, place, x["tile"], wall) if x["tile"] else list(DIRS)
                    if not x["tile"] and wall: untried = list(dict.fromkeys([outward(self.mem, place, self.pos, wall), *untried]))
                    tried = [d for d in dict.fromkeys(here.get("pushed", []) + here.get("blocked", []) + here.get("held", [])) if d in DIRS]
                    label = f"go to {self.label(ref, place)}"; key = _yx(x["tile"], label)
                    on_tile = bool(x["tile"] and self.current_place != self.mem.unplaced and tuple(self.pos) == tuple(x["tile"]))
                    if x["tile"] and not on_tile:
                        action = {"thing": x["idx"], "verb": "approach", "onto": True} if x["idx"] is not None else {"go_to": ref, "onto": True}
                        row = option("approach", f"walk onto {self.label(ref, place)}{f' ({wall})' if wall else ''}{self._where(x['tile'])}", action, "approach", target, ref, x["ident"], note=note)
                        row["notes"].extend(f"pressed {d}: {'blocked' if d in here.get('blocked', []) else 'someone stood there' if d in here.get('held', []) else 'moved, no exit'}" for d in tried)
                        reach = self.mem.get("reach", f"{place}@{x['tile'][0]},{x['tile'][1]}")
                        row["state"] = "worked" if x["crossed"] else "failed" if (x["status"] == "refuted" and x["reason"] != "ground continues beyond it") or row["intent_key"] in fails or (not (x["reason"] == "ground continues beyond it") and (reach and reach.get("n", 0) > 0 or tried)) else "new"  # a tile whose pushes already failed is no untried door
                        exits.append((key, row)); continue
                    for direction in [*untried, *tried] if untried else [None]:
                        fact = "all four pushes tried" if direction is None else f"pressed {direction}: blocked" if direction in here.get("blocked", []) else f"pressed {direction}: someone stood there" if direction in here.get("held", []) else f"pressed {direction}: moved, no exit" if direction in here.get("pushed", []) else "untried"
                        text = f"{label}{f' ({wall})' if wall else ''}{self._where(x['tile'])}, then press {direction}" if direction else f"{label}, all four pushes tried"
                        if direction and x["tile"]:
                            dx, dy = DIRS[direction]; neighbour = self.mem.get("tiles", f"{place}@{x['tile'][0]+dx},{x['tile'][1]+dy}") or {}
                            facts = [f"toward the {wall}"] if wall and direction == outward(self.mem, place, x["tile"], wall) else []
                            facts.append(f"onto a known exit to {self.place_label(neighbour['exit'].get('to'))}" if neighbour.get("exit") else "back onto floor you walked" if neighbour.get("floor") is True else "onto ground not yet seen")
                            text += f": {', '.join(facts)}"
                        if x["tile"] and on_tile: text = f"press {direction} here: {', '.join(facts)}" if direction else "all four pushes tried here"
                        row = option(tool, text, {**action, "push": direction} if direction else action, "approach", target, ref, x["ident"], note=note, push=direction)
                        if direction in tried: row["notes"].insert(1, fact)
                        continuing_ground = x["reason"] == "ground continues beyond it"
                        row["state"] = "worked" if x["crossed"] else "failed" if (x["status"] == "refuted" and not continuing_ground) or (direction is None or direction in tried) and not continuing_ground or row["intent_key"] in fails else "new"
                        exits.append((key, row))
                    continue
                label = f"{'go through' if history.get('uses') else 'go to'} {self.label(ref, place)}{self._where(x['tile'])}"
                door = {"tile": list(tiles[0]), "to": dest} if tiles else None
                resolved = self.resolve(action["go_to"], per, place) if action.get("go_to") else None
                row = option(tool, label, action, "approach", target, ref, x["ident"], door, note)
                if x["crossed"]: row["state"] = "worked"
                elif x["status"] == "refuted" and x["reason"] != "ground continues beyond it": row["state"] = "failed"
                if action.get("go_to") and self.plan(resolved, exit=door) is None: row["notes"].append("no known route from here (remembered walls block every path)")
                if beyond["dead_end"] and x["tile"] == beyond["through"]: row["notes"].insert(0, "everything unexplored from here is through this exit")
                exits.append((_yx(x["tile"], label), row))
            plain_groups, listed = {}, set()
            candidates = [(i, e, self.entity_ids.get(i)) for i, e in enumerate(ents)]
            rect = self._view_rect(self.pa, self.size) if self.size else None
            if rect:
                x0, y0, x1, y1 = rect
                candidates.extend((-1, r, r["id"]) for r in self.mem.rows("entities")
                                  if r.get("place") == place and r.get("tile") and x0 <= r["tile"][0] <= x1 and y0 <= r["tile"][1] <= y1
                                  and r["id"] not in on and r["id"] not in listed and r.get("state") != "merged" and r.get("status") != "gone" and r.get("src") != "map"
                                  and normalize_kind(r.get("kind")) not in TRANSIENT | ACTOR_KINDS and not _actor(r) and not _is_exit(r))
            def group_history(name, verb):
                # scan remembered names per group (O(n²)); index only if place entity counts justify it.
                members, seen = [], set()
                for r in self.mem.rows("entities"):
                    if r.get("place") != place or r.get("src") == "map" or r.get("status") == "gone" or r.get("state") == "merged" or (str(r.get("name") or "").casefold() != name.casefold() and self.label(f"thing:{r['id']}").casefold() != name.casefold()): continue
                    ref = f"thing:{r['id']}"; seen.add(r["id"])
                    members.append((ref, self.history(ref, place), fails.get(fail_key(place, verb, name if verb == "interact" else ref, inputs, ref))))
                for i, e, ident in candidates:
                    if not ident or ident in seen or not e.get("name") or (str(e.get("name")).casefold() != name.casefold() and self.label(thing_ref(ident)).casefold() != name.casefold()): continue
                    ref = thing_ref(ident); seen.add(ident)
                    members.append((ref, self.history(ref, place), fails.get(fail_key(place, verb, name if verb == "interact" else ref, inputs, ref))))
                return members
            for i, e, ident in candidates:
                kind, name = normalize_kind(e.get("kind")), e.get("name")
                if not name or kind in TRANSIENT or _is_exit(e) or (ident and ident in listed): continue  # two perceptions of one thing (one tile, one id) are one row
                if i >= 0 and self.size is not None and on_player(e.get("at"), player_at, self.size, self.tile_px): continue
                listed.add(ident)
                ref, where = thing_ref(ident), self._where(self._tile(ident))
                history = self.history(ref, place) if ref else {}
                target = name
                key = fail_key(place, "interact", target, inputs, ref)
                if kind not in ACTOR_KINDS and not history.get("talked") and not history.get("checked") and not history.get("walked_into") and key not in fails:
                    plain_groups.setdefault(name.casefold(), []).append((i, e, ident, ref, where))
                    continue
                label = f"talk to {self.label(ref)}{where}" if kind in ACTOR_KINDS else f"check {self.label(ref)}{where}"
                row = option("interact", label, {"thing": i if i >= 0 else ref, "verb": "interact"}, "interact", target, ref, ident)
                (actors if kind in ACTOR_KINDS else things).append((_yx(self._tile(ident) or e.get("at"), name), row))
            for group in plain_groups.values():
                group.sort(key=lambda item: (sum(abs(a - b) for a, b in zip(self._tile(item[2]) or self.pos, self.pos)), _yx(self._tile(item[2]), item[1].get("name"))))
                i, e, ident, ref, where = group[0]
                name = self.label(ref) if ref else e["name"]
                shown = f"{name} (nearest of {len(group)})" if len(group) > 1 else name
                label = f"check {shown}{where}"
                row = option("interact", label, {"thing": i if i >= 0 else ref, "verb": "interact"}, "interact", e["name"], ref, ident)
                members = group_history(name, "interact")
                own = next(((h, hit) for member, h, hit in members if member == ref), ({}, None))
                failed = bool(own[1])
                worked = bool(own[0].get("talked") or own[0].get("checked") is not None)
                row["state"] = "failed" if failed else "worked" if worked else row["state"]
                others = [m for m in members if m[0] != ref]
                if others:
                    outcome = next((hit.get("why") or "nothing changed" for _, _, hit in others if hit), None)
                    if outcome is None: outcome = next((str(h.get("checked") or "no response") for _, h, _ in others if h.get("talked") or h.get("checked") is not None), "not checked or talked")
                    row["notes"].append(f"{len(others)} other{'' if len(others) == 1 else 's'} named {e['name']} here: {outcome}")
                things.append((_yx(self._tile(ident) or e.get("at"), name), row))
            actors = [row for _, row in sorted(actors, key=lambda t: t[0])]
            things = [row for _, row in sorted(things, key=lambda t: t[0])]
            far_groups, goal = {}, {self.canon(t) for t in targets}
            for r in self.mem.rows("entities"):
                if r.get("place") != place or r.get("src") == "map" or r.get("state") == "merged" or not r.get("tile") or not r.get("name") or r["id"] in on or r["id"] in listed or r.get("status") in ("gone", "merged") or normalize_kind(r.get("kind")) in TRANSIENT or _is_exit(r): continue
                ref = f"thing:{r['id']}"
                history = self.history(ref, place)
                if not history.get("talked") and history.get("checked") is None and not history.get("walked_into") and fail_key(place, "approach", ref, inputs, ref) not in fails:
                    if not _actor(r) and self.canon(ref) not in goal: continue  # user decision 10-19: an off-screen static thing with no history is no row; walking or explore shows it again
                    far_groups.setdefault(self.label(ref).casefold(), []).append(r)  # like on-screen plain things: one row per name, the nearest member
                    continue
                far_groups[ref] = [r]  # history or a failure: its own row, with its notes
            for group_key, group in far_groups.items():
                group.sort(key=lambda r: (sum(abs(a - b) for a, b in zip(r["tile"], self.pos)), _yx(r["tile"], r["id"])))
                r = next((m for m in group if self.reachable(f"thing:{m['id']}", per, place)), None)  # offered = executable: the loop runs exactly resolve + plan
                if r is None: continue
                tile, ref = tuple(r["tile"]), f"thing:{r['id']}"
                shown = f"{self.label(ref)} (nearest of {len(group)})" if len(group) > 1 else self.label(ref)
                label = f"go to {shown}, not on screen{self._where(tile)}" + (f", last seen {step - r.get('last', step)} steps ago" if self._actor(r["id"], r) else "")
                row = option("go_to", label, {"go_to": ref}, "approach", ref, ref, r["id"])
                if not group_key.startswith("thing:"):
                    members = group_history(self.label(ref).casefold(), "approach")
                    own = next(((h, hit) for member, h, hit in members if member == ref), ({}, None))
                    failed = bool(own[1])
                    worked = bool(own[0].get("talked") or own[0].get("checked") is not None)
                    row["state"] = "failed" if failed else "worked" if worked else row["state"]
                    others = [m for m in members if m[0] != ref]
                    if others:
                        outcome = next((hit.get("why") or "nothing changed" for _, _, hit in others if hit), None)
                        if outcome is None: outcome = next((str(h.get("checked") or "no response") for _, h, _ in others if h.get("talked") or h.get("checked") is not None), "not checked or talked")
                        row["notes"].append(f"{len(others)} other{'' if len(others) == 1 else 's'} named {self.label(ref)} here: {outcome}")
                remembered.append((_yx(tile, r["name"]), row))
            remembered = [row for _, row in sorted(remembered, key=lambda t: t[0])]
            fronts = frontier_rows
            frontier_targets = {self.canon(t) for t in targets if str(t).startswith("thing:") and ((self.mem.get("entities", str(t).partition(":")[2]) or {}).get("kind") == "frontier" or str(t).partition(":")[2] in frontier_by_id)}
            focus = self.canon(getattr(self, "focus_target", None)) if self.canon(getattr(self, "focus_target", None)) in frontier_targets else next(iter(sorted(frontier_targets)), None)
            if fronts:
                available = []
                failed_cells = {}
                for frontier_row in fronts:
                    ident = frontier_row["id"]
                    intent = fail_key(place, "approach", "unexplored", inputs, f"explore:{place}:{ident}")
                    hit = fails.get(intent) or {}
                    failed = {tuple(cell) for cell in [*hit.get("failed_tiles", []), hit.get("failed_tile")] if cell}
                    if failed: failed_cells[ident] = failed
                goals = {tuple(cell) for frontier_row in fronts for cell in frontier_row.get("cells", []) if tuple(cell) not in failed_cells.get(frontier_row["id"], set())}
                paths_by_cell = self._routes_to(place, goals)
                for frontier_row in fronts:
                    if frontier_row.get("_dirs"):
                        for cell in frontier_row.get("cells", []):
                            if tuple(cell) in goals: paths_by_cell[tuple(cell)] = frontier_row["_dirs"]
                for frontier_row in fronts:
                    paths = [(paths_by_cell[cell], cell) for cell in map(tuple, frontier_row.get("cells", [])) if cell in paths_by_cell and cell not in failed_cells.get(frontier_row["id"], set())]
                    if paths:
                        path, cell = min(paths, key=lambda item: (len(item[0]), item[1]))
                        available.append((len(path), _yx(cell, frontier_row["id"]), frontier_row, path, cell))
                selected = sorted(available, key=lambda item: (item[0], item[1]))[:4]
                selected += [item for item in available if f"thing:{item[2]['id']}" in frontier_targets and item not in selected]
                for steps, _, frontier_row, path, cell in selected:
                    ident = frontier_row["id"]; ref = f"thing:{ident}"
                    way_note = None
                    if not spatial_goals and (way_in := self._way_in(place)) and sum(abs(self.pos[i]-way_in[i]) for i in (0, 1)) >= 3 and path:
                        vx, vy = DIRS[path[0]]; dot = vx*(self.pos[0]-way_in[0]) + vy*(self.pos[1]-way_in[1])
                        if dot: way_note = "away from where you came in" if dot > 0 else "back toward where you came in"
                    row = option("explore", f"explore {_frontier_name(frontier_row)}, {steps} steps", {"go_to": "unexplored", "frontier": ident, "dir": path[0] if path else _direction(self.pos, cell)}, "approach", "unexplored", ref, ident, note=way_note, route_hint=path, intent_key=fail_key(place, "approach", "unexplored", inputs, f"explore:{place}:{ident}"))
                    explores.append(row)
            for p in self.mem.rows("places"):
                pid = p["id"]
                if pid == place or pid not in live or p.get("screen") != "world": continue
                label = self.place_label(pid)
                found = self.resolve(label, per, place)
                legs = self.plan(found) if found and found["kind"] == "place" and found["tile"] else None
                if not legs: continue
                first = legs[0]
                exit_tile = first.get("exit_tile")
                exit = next((x for x in self._exits(first["place"], live) if any(d["tile"] == exit_tile for d in x["doors"])), None) if exit_tile else None
                via = self.label(exit_ref(exit), first["place"]) if exit else first["push"]
                ref = f"place:{pid}"
                place_label_ = f"go to {label}, via {via}"
                visits = p.get("visits", 0)
                far = self.beyond(pid)["exits"].values()
                suffix = _beyond_suffix({k: sum(x[k] for x in far) for k in ("unused_exits", "unexplored")})
                note = f"visited {visits}×, last step {p.get('last', 0)}{suffix}"
                row = option("go_to", place_label_, {"go_to": ref}, "approach", label, ref, note=note)
                if visits: row["state"] = "worked"
                places.append((_yx(found["tile"], label), row))
            places = [row for _, row in sorted(places, key=lambda t: t[0])]
            nav = [row for _, row in sorted(exits, key=lambda t: t[0])] + actors + things + remembered + explores + places
            rows = sorted(nav, key=lambda r: ("new", "worked", "failed").index(r["state"])) + [free(free_label)]  # stable: state groups, order kept within
        return [{"n": n, **row} for n, row in enumerate(rows, 1)]
    def occupied(self, place):  # actors hold tiles of the current place only; another place's actors are stale
        return self.actor_tiles if place == self.current_place else frozenset()
    def explore_dirs(self, place, fails=None):
        if not self.tile_px: return {}
        span = [max(1, self.size[i] // self.tile_px // 2) for i in (0, 1)] if self.size else [4, 4]
        candidates, routes, failed = unexplored(self.mem, place), {}, {}
        fails = fails or {}
        unseen = Counter(d for target in candidates if (d := _direction(self.pos, target)))
        for target in sorted(candidates):
            direction = _direction(self.pos, target)
            if not direction: continue
            dirs = route(self.mem, place, self.pos, target, occupied=self.occupied(place))
            if dirs is None: continue
            item = (dirs, target); key = f"explore:{place}:{target[0]},{target[1]}"
            if fail_key(place, "approach", "unexplored", (), key) in fails:
                if direction not in failed or (len(dirs), target) < (len(failed[direction][0]), failed[direction][1]): failed[direction] = item
            elif direction not in routes or (len(dirs), target) < (len(routes[direction][0]), routes[direction][1]): routes[direction] = item
        for direction, item in failed.items(): routes.setdefault(direction, item)
        result = {}
        for direction, (dirs, target) in routes.items():
            tail, here = [], target
            for _ in range(span[0 if direction in ("LEFT", "RIGHT") else 1]):
                if route_refuses(self.mem, place, here, direction, occupied=self.occupied(place)): break
                tail.append(direction); dx, dy = DIRS[direction]; here = here[0] + dx, here[1] + dy
            result[direction] = {"dirs": dirs + tail, "steps": len(dirs), "unseen": unseen[direction], "to": target}
        return result
    def beside(self, place, pos, tile):  # nearest reachable free tile beside tile and the direction that faces it: (stand, facing, dirs)
        rows = {(r["x"], r["y"]): r for r in self.mem.rows("tiles") if r.get("place") == place}; occupied = self.occupied(place); near = []
        for d, (dx, dy) in DIRS.items():
            t = tile[0]-dx, tile[1]-dy
            if rows.get(t, {}).get("floor") is False: continue
            if (dirs := route(self.mem, place, pos, t, occupied=occupied)) is not None: near.append((t, d, dirs))
        return min(near, key=lambda q: (abs(q[0][0]-pos[0])+abs(q[0][1]-pos[1]), q[1])) if near else None
    def _through(self, exit, place):  # path to place whose first leg is the chosen exit's own door ({"tile", "to"}); None if no such exit or no way on
        live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}
        cur, tile = self.current_place, tuple(exit["tile"])
        rec = next((r for r in self._exits(cur, live) if any(d["tile"] == tile for d in r["doors"])), None)
        rest = self._paths(rec["to"]).get(place) if rec else None
        return None if rest is None else [(cur, rec), *rest]
    def canon_place(self, pid):  # a merged place's live place: its counters and identity follow it
        seen = set()
        while (row := self.mem.get("places", pid)) and row.get("state") == "merged" and row.get("into") and pid not in seen: seen.add(pid); pid = row["into"]
        return pid
    def plan(self, target, exit=None, push=None, onto=False):  # exit: the chosen exit ({"tile", "to"}) travels through its own door
        if not target or not target.get("tile") or not self.current_place or not self.tile_px: return None
        path = self._through(exit, target["place"]) if exit and exit.get("tile") else self._paths(self.current_place).get(target["place"])
        if path is None: return None
        legs, pos = [], self.pos
        p = self.current_place
        for p, rec in path:
            for door in rec["doors"]:  # the representative door first; another door of the same exit if its route is infeasible
                tile = door["tile"]; dirs = route(self.mem, p, pos, tile, occupied=self.occupied(p))
                if dirs is not None: break
            else: return None
            legs.append({"place": p, "dirs": dirs, "push": door["dir"], "expect": door["to"], "exit_tile": tile, "arrive": tuple(door["arrive"])}); pos, p = tuple(door["arrive"]), door["to"]
        if target["kind"] == "place" and legs: return legs  # being there is the goal: a walk on to the place's anchor tile can step onto stairs (LV27b 263)
        tile = tuple(target["tile"]); facing = None
        if target["kind"] == "memory":
            found = self.beside(p, pos, tile)
            if found is None: return None
            tile, facing, dirs = found
        else: dirs = route(self.mem, p, pos, tile, occupied=self.occupied(p))
        if dirs is None: return None
        if target["kind"] == "exit":
            if onto:
                legs.append({"place": p, "dirs": dirs, "push": None, "expect": None, "target": target})
                return legs
            exit_record = target.get("exit") or {}
            push = push or next((door.get("dir") for door in exit_record.get("doors", []) if tuple(door["tile"]) == tile and door.get("dir")), None) or exit_record.get("dir") or next(iter(push_dirs(self.mem, p, tile, exit_record.get("placement"))), None)
            if push is None: return None
            if exit_record.get("to"): legs.append({"place": p, "dirs": dirs + [push], "push": None, "expect": exit_record["to"], "exit_tile": tile, "target": target})
            else: legs.append({"place": p, "dirs": dirs, "push": push, "expect": None, "cross": True, "exit_tile": tile, "target": target})
        else: legs.append({"place": p, "dirs": dirs + ([facing] if facing else []), "push": None, "expect": None, "target": target})
        return legs
    def travel(self, ctx, legs, step, trace=None):
        results, inputs, place, bumps = [], 0, self.current_place, 0; self._travel_cut = self._travel_open = False; self._travel_push = self._travel_push_from = None; self._travel_bumps = 0; self._travel_segments = []; self._travel_screen_leg = len(legs) == 1 and (legs[0].get("target") or {}).get("kind") == "screen"  # open: a cut travel could not place; the loop re-identifies
        def land_segments(edge, observed):
            settled = observed or edge and edge.get("settled", edge.get("src") != "inferred")
            post = self._travel_segments[1:]
            if settled:
                self._settle(post, "absorbed"); self._odo_stats["absorbed"] += len(post)
            elif post:
                dropped = post[:-1]; self._odometer_fold(post[-1], place, step); self._odo_stats["dropped"] += _log_count(dropped); self._settle(dropped, "dropped")
        if self._odo_screen is None: self._odo_screen = {"screen": (self.mem.get("places", place) or {}).get("screen")}
        for n, leg in enumerate(legs, 1):
            if inputs >= TRAVEL_MAX_INPUTS: break
            if leg["place"] != place: return self._travel_result(results, "blocked", f"leg {n} unexpected place", ctx)
            current = leg
            while True:
                result = approach(replace(ctx, max_inputs=min(ctx.max_inputs, TRAVEL_MAX_INPUTS-inputs)), self.pa, self.pa,
                                  exit_target="exit" if current.get("expect") or current.get("cross") else None, route={"dirs": current["dirs"], "push": current.get("push")})
                if result.failure: result = replace(result, failure={**result.failure, "place": place})
                self._travel_push = current.get("push") or (current["dirs"][-1] if current.get("expect") and current["dirs"] else None)
                results.append(result); inputs += result.inputs
                # the skill checks every press for a cut; first vs last frame of a long walk is a scroll, not a cut (m1_decide2 replay step 42)
                through = getattr(result.after, "info", {}).get("frame_seq", self.odometer.seq)
                self._travel_segments = self._odometer_drain(through, place, step, result.moves)
                is_cut = result.reason == "scene cut" or result.blank_seen or any(segment.get("cut") for segment in self._travel_segments); self._travel_cut |= is_cut
                for segment in self._travel_segments[:1] if is_cut else self._travel_segments: self._odometer_fold(segment, place, step)
                self._travel_push_from = tuple(result.moves[-1].get("_tile", self.pos)) if result.moves and isinstance(result.moves[-1], dict) else self.pos
                if result.reason == "no response" and not is_cut: return self._travel_result(results, "blocked", f"leg {n} no response", ctx)
                target = current.get("target") or {}; target_tile = target.get("tile"); directions = [m.get("dir") if isinstance(m, dict) else m[0] for m in result.moves]
                screen_facing = not current.get("push") and not current.get("cross") and target.get("kind") == "screen" and target_tile and current["dirs"] and directions == current["dirs"] and tuple(self.pos[i] + DIRS[current["dirs"][-1]][i] for i in (0, 1)) == tuple(target_tile)
                if result.reason != "route blocked" or is_cut or not result.failure or result.failure.get("stage") != "route" or self._facing_target(current, result) or screen_facing: break
                bumps += 1; self._travel_bumps = bumps
                if bumps >= BUMPS or inputs >= TRAVEL_MAX_INPUTS: break
                target = current.get("exit_tile") or (current.get("target") or {}).get("tile")
                if target is None: break
                target = tuple(target); target_kind = (current.get("target") or {}).get("kind")
                if target_kind == "memory" or not current.get("push") and target in self.occupied(place):
                    found = self.beside(place, self.pos, target)
                    dirs = found[2] + [found[1]] if found else None
                else: dirs = route(self.mem, place, self.pos, target, occupied=self.occupied(place))
                if dirs is None: break
                if current.get("expect") and not current.get("push") and current["dirs"]: dirs = dirs + [current["dirs"][-1]]
                current = {**current, "dirs": dirs}
            if leg.get("expect"):
                if not is_cut and result.failure and result.failure.get("stage") == "route": return self._travel_result(results, "blocked", f"leg {n} route blocked", ctx)  # the route never reached the exit: not an exit mismatch
                if is_cut and len(directions) < len(current["dirs"]): self._travel_open = True; return self._travel_result(results, "done", f"leg {n} scene cut", ctx)  # a cut before the route's last press is another event (e.g. a modal screen); the loop re-identifies the place
                arrival = self._arrival(result.after, trace) if trace else None
                cut_dir = leg.get("push") or next((m.get("dir") if isinstance(m, dict) else m[0] for m in reversed(result.moves) if m), None)
                for segment in self._travel_segments[1:]: segment["_place"], segment["_screen"] = leg["expect"], {"screen": (self.mem.get("places", leg["expect"]) or {}).get("screen")}
                edge = exit_to(self.mem, place, tuple(leg["exit_tile"]), cut_dir)
                if not is_cut:
                    key = _cross_key(place, tuple(leg["exit_tile"]), leg["expect"]); row = self.mem.get("crossings", key) or {"id": key, "n": 0}
                    self.mem.upsert("crossings", {**row, "miss": row.get("miss", 0) + 1}); push_failed(self.mem, place, tuple(leg["exit_tile"]), self._travel_push, step)
                    return self._travel_result(results, "blocked", f"leg {n} exit mismatch", ctx)
                hit = None
                if not arrival and edge and edge.get("src") == "inferred" and self.tile_px and (hit := self.mem.seen_view(result.after, "world", place, self.tile_px)) and hit[0] != leg["expect"]:
                    arrival = (hit[0], tuple(hit[1]), "view")  # a guessed exit does not outrank the pixels of where you stand (LV27b 265: stairs "to outside" landed in a room)
                if arrival and (arrival[2] in ("dialogue", "menu", "battle") or (self.mem.get("places", arrival[0]) or {}).get("screen") in ("dialogue", "menu", "battle")): return self._travel_result(results, "blocked", f"leg {n} modal opened", ctx)
                wrong = arrival and arrival[0] != leg["expect"]
                mismatch = wrong or not edge or edge.get("to") != leg["expect"] or arrival and tuple(edge["arrive"]) != arrival[1]
                if mismatch:
                    if not arrival: self._travel_open = True; return self._travel_result(results, "blocked", f"leg {n} exit mismatch", ctx)
                    mark_exit(self.mem, place, tuple(leg["exit_tile"]), cut_dir, *arrival[:2], step); self._cross(place, tuple(leg["exit_tile"]), arrival[0], arrival[1], step)
                    self.pos, place = arrival[:2][1], arrival[0]; self._land(place)
                    land_segments(edge, arrival is not None)
                    self._travel_segments = []
                    return self._travel_result(results, "blocked", f"leg {n} {'arrival' if wrong or edge and edge.get('to') == leg['expect'] else 'exit'} mismatch", ctx)
                unconfirmed = not arrival and not hit and edge.get("src") == "inferred"  # a guessed exit and no pixels that agree with it
                if not arrival and edge.get("src") == "inferred":
                    self.mem.match_place({"screen": "world"}, step, prev=place, cut=True, exit=(*leg["exit_tile"], edge.get("dir")))
                    arrive = self._locate(leg["expect"], result.after); edge = exit_to(self.mem, place, tuple(leg["exit_tile"]), cut_dir) or edge
                else: arrive = arrival[1] if arrival else tuple(edge["arrive"])
                self._cross(place, tuple(leg["exit_tile"]), leg["expect"], arrive, step)
                self.pos, place = arrive, leg["expect"]
                self._land(place)
                land_segments(edge, arrival is not None)
                self._travel_segments = []
                if unconfirmed: self.current_place, self._travel_open = leg["place"], True; return self._travel_result(results, "done", "", ctx)  # the loop re-identifies the landing from the settled frame, leaving from the place it left
            elif result.status != "done" and not (result.reason == "route blocked" and (self._facing_target(current, result) or screen_facing)):
                return self._travel_result(results, result.status, f"leg {n} {result.reason or result.status}", ctx)
            if is_cut and not leg.get("expect"): self._travel_open = True; return self._travel_result(results, "done", f"leg {n} scene cut", ctx)  # a real cut, not a failure; the loop re-identifies the place
        self.current_place = place
        if inputs >= TRAVEL_MAX_INPUTS and len(results) < len(legs): return self._travel_result(results, "blocked", f"leg {len(results)+1} input limit", ctx)
        return self._travel_result(results, "done", "", ctx)
    def _arrival(self, image, trace):
        if not trace.path.exists(): return None
        digest = hashlib.sha256(image.tobytes()).hexdigest(); live = {p["id"] for p in self.mem.rows("places") if p.get("state") != "merged"}; rows = map(json.loads, trace.path.open(encoding="utf8"))
        matches = {(row["place"], tuple(prior["tile"]), row.get("screen")) for prior, row in pairwise(rows) if row.get("frame_hash") == digest and prior.get("place") in live and row.get("place") in live and prior.get("next_place") == row["place"] and prior.get("tile")}; return next(iter(matches)) if len(matches) == 1 else None
    def _land(self, place):
        self.current_place, self.drift, self.drift_ref = place, None, None; self._odo_px = (0, 0); self.entity_tiles, self.entity_ids, self.actor_tiles = {}, {}, frozenset()
    def _facing_target(self, leg, result):
        target = leg.get("target"); dx, dy = DIRS[leg["dirs"][-1]] if leg["dirs"] else (0, 0)
        if not target or target.get("kind") != "memory" or [m.get("dir") if isinstance(m, dict) else m[0] for m in result.moves] != leg["dirs"]: return False
        return (self.pos[0]+dx, self.pos[1]+dy) == tuple(target["tile"])
    def _travel_result(self, results, status, reason, ctx, failure=None):
        moves = [m for r in results for m in r.moves]
        # a done travel has no failure: an accepted final facing press is blocked in its skill but not a failure here
        failure = (failure or (results[-1].failure if results else None)) if status == "blocked" else None
        if status == "blocked" and getattr(self, "_travel_screen_leg", False) and reason.startswith("leg 1 "): reason = reason[6:]
        if failure:
            step_dir = DIRS.get(failure.get("direction")); ahead = (self.pos[0] + step_dir[0], self.pos[1] + step_dir[1]) if step_dir else None
            blockers = [i for i, t in self.entity_tiles.items() if ahead and tuple(t) == ahead]
            failure = {**failure, "tile": tuple(self.pos), **({"blocker_id": blockers[0]} if len(blockers) == 1 else {}), **({"bumps": BUMPS} if getattr(self, "_travel_bumps", 0) >= BUMPS else {})}
        screen_leg = getattr(self, "_travel_screen_leg", False); reason = "scene cut" if screen_leg and status == "done" and reason.endswith("scene cut") else f"travel: {reason}" if reason and not (status == "blocked" and screen_leg) else reason
        self._travelled = SkillResult(status, reason, sum(r.inputs for r in results), sum(r.calls for r in results), results[0].before if results else ctx.env.screenshot(), results[-1].after if results else ctx.env.screenshot(), tuple(map(sum, zip(*(r.scroll for r in results)))) if results else (0, 0), any(r.blank_seen for r in results), moves, next((m.get("self_at") for m in reversed(moves) if isinstance(m, dict) and m.get("self_at") is not None), None), failure, settled=all(r.settled is not False for r in results)); self._travelled.bumps = getattr(self, "_travel_bumps", 0); return self._travelled
    def name(self, place, name, step):
        row, name = self.mem.get("places", place), str(name or "").strip()
        if row and row.get("screen") == "world" and _nameable(name): self.mem.name_place(place, name, step)

    def _views_agree(self, src, dst, dx, dy):  # one tile of one place looks the same whichever way it was reached: a stored view of src and of dst on the same tile that differ are two places
        at = {}
        for v in self.mem.rows("views"):
            home, (ox, oy), _ = self.mem._home(v["place"]); at.setdefault(home, {})[(v["pos"][0] + ox, v["pos"][1] + oy)] = v
        return all(w["shape"] != v["shape"] or _view_score(_stored(v), _stored(w), 0, 0) >= VIEW_MATCH for (x, y), v in at.get(src, {}).items() if (w := at.get(dst, {}).get((x + dx, y + dy))))

    def merge(self, src, dst, step, offset):
        if src == dst: return True
        dx, dy = offset
        if not self._views_agree(src, dst, dx, dy):
            row = self.mem.get("places", src) or {}
            if row.get("merge_refused", [None])[0] != dst: self.mem.upsert("places", {**row, "merge_refused": [dst, step, "views disagree"]})
            return False
        for row in self.mem.rows("crossings"):
            origin, other = row["id"].split(">", 1); place, tile = origin.split("@", 1)
            if place != src and other != src: continue
            x, y = map(int, tile.split(",")); key = _cross_key(dst if place == src else place, (x + dx, y + dy) if place == src else (x, y), dst if other == src else other)
            saved = self.mem.get("crossings", key) or {}
            self.mem.upsert("crossings", {**row, "id": key, "n": row.get("n", 0) + saved.get("n", 0), "last": max(row.get("last", 0), saved.get("last", 0))})
        entities = self.mem.rows("entities")
        left = [e for e in entities if e.get("place") == src and e.get("state") != "merged"]
        for t in self.mem.rows("tiles"):
            if t.get("place") == src:
                x, y = t["x"] + dx, t["y"] + dy; tid = f"{dst}@{x},{y}"; other = self.mem.get("tiles", tid)
                if other:
                    t = {**other, "floor": True if True in (t.get("floor"), other.get("floor")) else False if t.get("floor") is other.get("floor") is False else None,
                         "blocked": list(dict.fromkeys(other.get("blocked", []) + t.get("blocked", []))),
                         "pushed": list(dict.fromkeys(other.get("pushed", []) + t.get("pushed", []))), "exit": other.get("exit") or t.get("exit"), "step": step}
                else: t = {**t, "id": tid, "place": dst, "x": x, "y": y, "step": step}
                self.mem.upsert("tiles", t)  # src rows stay as history: readers skip rows of merged places
        for t in self.mem.rows("tiles"):
            ex = t.get("exit")
            if t.get("place") != src and ex and ex.get("to") == src:
                self.mem.upsert("tiles", {**t, "exit": {**ex, "to": dst, "arrive": [ex["arrive"][0] + dx, ex["arrive"][1] + dy]}})
        targets, redirects, used = [e for e in entities if e.get("place") == dst and e.get("state") != "merged"], {}, set()
        for e in left:
            tile = [e["tile"][0] + dx, e["tile"][1] + dy] if e.get("tile") else None
            duplicate = next((r for r in targets if r["id"] not in used and _actor(r) == _actor(e) and tile and r.get("tile")
                              and max(abs(tile[i] - r["tile"][i]) for i in (0, 1)) <= STATIC_GATE), None)
            if duplicate:
                saved = self.mem.get("entities", duplicate["id"])
                self.mem.upsert("entities", {**saved, "seen": saved.get("seen", 0) + e.get("seen", 0), "last": max(step, saved.get("last", step)),
                    "called": saved.get("called") or e.get("called"),
                    "aliases": list(dict.fromkeys([*saved.get("aliases", []), *e.get("aliases", []), *([e["name"]] if e.get("name") != saved.get("name") else [])])),
                    "kinds": list(dict.fromkeys([*saved.get("kinds", []), *e.get("kinds", []), *([e["kind"]] if e.get("kind") != saved.get("kind") else [])]))})
                self.mem.upsert("entities", {**e, "state": "merged", "into": duplicate["id"]}); used.add(duplicate["id"])
                redirects[e["id"]] = duplicate["id"]
            else:
                moved = {**e, "place": dst, **({"tile": tile} if tile else {}), "last": step}
                self.mem.upsert("entities", moved); targets.append(moved)
        for r in self.mem.rows("relations"):
            s, o = redirects.get(r.get("s"), dst if r.get("s") == src else r.get("s")), redirects.get(r.get("o"), dst if r.get("o") == src else r.get("o"))
            if (s, o) != (r.get("s"), r.get("o")): self.mem.upsert("relations", {**r, "s": s, "o": o})
        p = self.mem.get("places", src)
        self.mem.upsert("places", {**p, "state": "merged", "into": dst, "offset": [dx, dy]})
        if self.current_place == src: self.pos = (self.pos[0] + dx, self.pos[1] + dy); self._odo_px = (0, 0); self.current_place = dst
        return True
