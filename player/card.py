"""The situation card and its options: only measured and game facts become options; at most 3 guesses, worded as guesses; `buttons` last."""
from collections import Counter
import re
from types import SimpleNamespace
from dataclasses import dataclass

from PIL import ImageDraw

from bench.executor import DELTA
from player import know
from player.review import COMPASS_WORDS
from player.senses import COLS, PLAYER, ROWS

KINDS = ("explore", "exit", "talk", "frontier", "thing", "place", "cell", "pick", "repeat", "type", "buttons", "press", "rim")
DEST = KINDS[1:6]  # the kinds that name a destination: one mechanism (act.travel) carries them out
MAX_OPTIONS, CARD_CAP, KEEP, DESTS, THINGS = 16, 1700, 3, 5, 8  # KEEP: the last decisions the card never drops; DESTS: destination options at most besides things; THINGS: person/object/door/sign options at most
CELL = ("cell", "walk to a cell on the grid and press A (give \"cell\": a letter and a number from the gridded picture)", None, "measured")  # for what the code did not list
CELLS = False  # the grid option, off: scripts/k_grid.py found the decider names A1 for any target (0 of 10 right); set True to offer it again
COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}
CURSOR = "▶"  # the menu cursor glyph; the letter table is seeded with its hash (it is never learned from the teacher: Letters.learn skips cursors)
FROZEN, FREEZE_KEYS = 10, ("B", "START", "SELECT", "UP", "DOWN", "LEFT", "RIGHT")  # decisions without a changed pixel that make the screen look frozen; the buttons then offered one by one


@dataclass
class Option:
    n: int; kind: str; text: str; target: object; source: str


@dataclass
class Dest:
    """Where an option goes. exit/talk: the edge (pos, dir) of `area`; thing/place: the cell `pos` (None: anywhere in `area`), facing `dir` there; frontier: untried edges on `bearing`."""
    kind: str; area: str; pos: tuple | None = None; dir: str | None = None; bearing: str | None = None; name: str = ""; handle: str = ""; lead: str = ""  # lead: the id of the lead this destination serves
    walk: bool = False  # a thing: walk into it (a door, stairs) instead of walking up to it and pressing A once


@dataclass
class Order:
    """A chosen destination still being carried out across decisions."""
    option: Option; step: int; n: int = 0  # n: decisions it continued without the decider


def _groups(row, battle):
    """[(start col, text)] of the entries in one row of glyph characters: words joined while at most one blank apart; box borders ('?' words) dropped.
    A battle row with exactly two words is two entries (FIGHT PKMN / ITEM RUN)."""
    words = [m for m in re.finditer(r"\S+", row) if set(m.group()) != {"?"}]
    groups = []
    for m in words:
        if groups and m.start() - groups[-1][2] <= 1: groups[-1][1] += " " + m.group(); groups[-1][2] = m.end()
        else: groups.append([m.start(), m.group(), m.end()])
    if battle and len(groups) == 1 and len(groups[0][1].split()) == 2:
        a, b = words[:2]; groups = [[a.start(), a.group(), a.end()], [b.start(), b.group(), b.end()]]
    return [(g[0], g[1]) for g in groups]


def menu(s):
    """(Reading, entries): entries are (row, col, text, has_cursor) of the menu the cursor glyph sits in; [] when no row has one.
    The cursor row sets the entry columns; other rows within 2 glyph rows of each other count only where an entry starts at one of those columns."""
    reading = s.letters.read(s.view.glyphs)
    rows = [(r, "".join(s.letters.char(g) or "?" for g in row)) for r, row in enumerate(s.view.glyphs)]
    cursor = next(((r, t) for r, t in rows if CURSOR in t), None)
    if cursor is None: return reading, []
    battle = s.layouts.get(s.view.layout) == "battle"
    at, text = cursor; starts = sorted({c for c, _ in _groups(text.replace(CURSOR, " "), battle)})
    chain = [at]
    for r, t in sorted(rows, key=lambda p: abs(p[0] - at)):  # rows joined to the cursor row by gaps of at most 2
        if r != at and (min(chain) - 2 <= r <= max(chain) + 2) and _groups(t, battle): chain.append(r)
    entries = []
    for ri, (r, t) in enumerate(p for p in rows if p[0] in sorted(chain)):
        for c, name in _groups(t.replace(CURSOR, " "), battle):
            if c in starts: entries.append((ri, starts.index(c), name, r == at and t.find(CURSOR) + 1 == c))
    return reading, entries


def kind(s):
    """'world', 'menu' (a choice is on screen), 'text' (a box with nothing to choose: carry_out advances it, the decider never sees it) or 'picture' (a full screen a menu pick opened: not a place)."""
    if s.view.layout == "open" and getattr(getattr(s, "map", None), "boxed", False): return "picture"
    if s.view.layout == "open" or s.layouts.get(s.view.layout) == "world": return "world"
    return "menu" if menu(s)[1] else "text"


def screen(s):
    """The glyphs of the whole screen with the cursor glyph masked; None when no menu. A menu pick is idle when this is the same after it played out (a typed letter changes it, a cursor move does not)."""
    blank = s.letters.blank()
    return tuple(tuple(blank if s.letters.char(g) == CURSOR else g for g in row) for row in s.view.glyphs) if kind(s) == "menu" else None


def rows(s):
    """The text of each glyph row, the cursor shown as a blank and an unreadable glyph as '?': a screen compared before and after a press."""
    return ["".join(" " if (c := s.letters.char(g)) == CURSOR else c or "?" for g in row) for row in s.view.glyphs]


def typed(before, after):
    """'text field changed: now "AB"' when 1 to 3 glyph rows differ between two `rows` (a typed letter), else ''. More rows than that is a new screen, not a small change."""
    now = [b.strip(" ?") for a, b in zip(before, after) if a != b]
    return f'text field changed: now "{" / ".join(now)}"' if 0 < len(now) <= 3 else ""


def keyboard(s):
    """[(row, text)] of a text-entry screen: 3 or more glyph rows of 5 or more cells of one glyph each (a border or an unreadable glyph counts as one); [] otherwise. Names no game."""
    out = [(r, t) for r, t in enumerate(rows(s)) if len(w := t.split()) >= 5 and all(len(x) <= 2 for x in w)]
    return out if len(out) >= 3 else []


def cursor_at(s): return next(((r, c) for r, row in enumerate(s.view.glyphs) for c, g in enumerate(row) if s.letters.char(g) == CURSOR), None)


def _dist(a, b): return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _untried_there(mp, e): return len(mp.untried(e.to_area, e.to_pos))


def ago(mp, area):
    """', you left it N decisions ago' for an area the player was in before."""
    return f"; you left it {mp.step - mp.left[area]} decisions ago" if area in mp.left else ""


def _label(a):
    """What the player can call an area: the name game text gave it, else the commonest region name on its cells, else what it looks like."""
    region = Counter(a.names.values()).most_common(1)
    return a.name or (region[0][0] if region else None) or (f'the place that looks like "{a.caption}"' if a.caption else None)


def _places(s, skip):
    """Other areas the player can name and reach over recorded exits, nearest first, except those one exit already leads to."""
    mp, out = s.map, []
    for a in mp.areas.values():
        trip = mp.trip(a.id) if a.id != mp.area and a.id not in skip and _label(a) else None
        if trip:
            legs = len(trip[1])
            out.append((trip[0], ("place", f"go to {_label(a)} ({a.id}; {legs} area{'s' * (legs > 1)} away, {trip[0]} steps{ago(mp, a.id)})", Dest("place", a.id, name=_label(a)), "measured")))
    return [o for _, o in sorted(out, key=lambda p: p[0])]


def _checked(mp, d):
    """Was the thing at Dest `d` ever tried: the interact button pressed facing it, or (a door, stairs) an exit crossed there."""
    at = tuple(d.pos)
    return any(e.area == d.area and e.dir in DELTA and ((e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) == at and sum(e.asked.values()) or e.tries and tuple(e.pos) == at) for e in mp.edges.values())


def _things(s, skip, wide=0):
    """One option per person, object, door, stairs and sign believed on screen or remembered in this area, built from the records (know.things), THINGS at most."""
    return [("thing", text, Dest("thing", t.area, tuple(t.pos), name=name, walk=t.kind in ("door", "stairs")), source) for text, name, source, t in know.things(s, wide or THINGS)
            if okey("thing", Dest("thing", t.area, tuple(t.pos)), s) not in skip]


def _leads(s):
    """(destinations, unmatched): an open lead whose target the records name and have seen becomes a destination (first in the listing); the rest (named but not seen yet, or unnamed) wait for the frontier ordering."""
    out, rest = [], []
    for l in getattr(s, "objectives", []):
        if l["status"] != "open": continue
        d, _ = know.resolve(l, s)
        if not d or (d.area == s.map.area and d.pos is None): rest.append(l); continue
        out.append((d.kind, f"go to {d.name} (lead {l['id']}; {d.steps} steps)", Dest(d.kind, d.area, d.pos, name=d.name, lead=l["id"]), "measured"))
    return out, rest


def _world(s, skip=(), wide=0):
    """(measured, explore, said, rim): at most DESTS destination options with handles D1... in listing order besides the things (THINGS at most), and `explore`. `skip`: option keys left off; `wide`: no caps (the step back's untested list)."""
    mp = s.map; here = mp.pos
    live = lambda group: [o for o in group if okey(o[0], o[2], s) not in skip]
    left = {(u[1][0] + DELTA[u[2]][0], u[1][1] + DELTA[u[2]][1]) for u in mp.untried()}
    ways = [("exit", f"go through the way out, {n} steps {COMPASS[mp.bearing(at, d)]} (from its look, not tried here)", Dest("exit", mp.area, at, d, name="the way out"), "measured") for n, at, d in mp.ways()[:wide or 1]]
    explore = ("explore", f"walk the unknown parts of this room ({len(left)} unknown cells left): moves only, never presses A; stops at any text or menu", None, "measured") if left else None
    best, exits, said, fronts = {}, [], [], []  # best: one exit per (way, place it leads to): the edge with the most cuts, then the nearest
    for e in mp.exits(mp.area):  # a cut after A (a battle, a scripted warp) is not an exit one can walk through
        k = (e.to_area, e.dir)
        if e.dir in COMPASS and e.n >= best.get(k, e).n: best[k] = e
    for e in sorted(best.values(), key=lambda e: _dist(e.pos, here))[:wide or 2]:
        to = mp.region(e.to_area, e.to_pos) or e.to_area
        exits.append(("exit", f"take the exit {COMPASS[e.dir]} at {_dist(e.pos, here)} steps away, to {to} ({e.to_area}; {_untried_there(mp, e) or 'nothing'} untried there; cut {e.n} of {e.tries} presses{ago(mp, e.to_area)}"
                              + (f"; failed {e.failed} times" if e.failed else "") + ")", Dest("exit", e.area, e.pos, e.dir, name=to), e.source))
    src = {(l["where"]["area"], tuple(l["where"]["pos"]), l["where"]["facing"]) for l in getattr(s, "objectives", []) if l.get("where")}  # a source a shown lead came from keeps its own line
    leads, rest = _leads(s)
    things = live(_things(s, skip, wide)); there = {(o[2].area, o[2].pos) for o in [*things, *leads]}
    heard = [e for e in mp.edges.values() if e.area == mp.area and e.asked["text"] and (mp.area, (e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1])) not in there]  # a thing listed by name already says what it said
    old = [e for e in heard if e.asked["text"] >= 2 and e.again >= e.asked["text"] - 1 and not e.opens and (e.area, tuple(e.pos), e.dir) not in src]  # read 2 or more times, the same text each time
    for e in sorted((e for e in heard if e not in old), key=lambda e: _dist(e.pos, here))[:wide or 2]:
        n, of = e.asked["text"] - e.again, sum(e.asked.values()) - e.again  # identical re-reads are not counted
        if e.opens: said.append(("talk", f"open the menu facing {COMPASS[e.dir]} again, from {_dist(e.pos, here)} steps away (rows: {', '.join(e.opens[:3])}{', ...' * (len(e.opens) > 3)}; {n} of {of} presses opened it)", Dest("talk", e.area, e.pos, e.dir), "measured")); continue
        shown = f'"{e.said[:70]}"' if e.said else "a message"
        said.append(("talk", f"press A facing {COMPASS[e.dir]} from {_dist(e.pos, here)} steps away: pressing A there showed {shown}, {n} of {of}", Dest("talk", e.area, e.pos, e.dir), "measured"))
    fold = []  # the one line for every source read again: it takes no destination slot (it replaces the lines the sources had)
    if old:
        e = min(old, key=lambda e: e.read_at)  # the least recently read
        fold.append(("talk", f"re-read something already read here ({len(old)} place{'s' * (len(old) > 1)})", Dest("talk", e.area, e.pos, e.dir, bearing="reread"), "measured"))
    for d, group in sorted(mp.frontier().items(), key=lambda p: p[1][0]):
        fronts.append(("frontier", f"go to the frontier {COMPASS[d]} of here: {len(group)} unknown edge{'s' * (len(group) > 1)}, nearest {group[0][0]} steps", Dest("frontier", mp.area, group[0][1], group[0][2], d, f"the frontier {COMPASS[d]}"), "measured"))
    exits, said, fronts, fold, ways = live(exits), live(said), live(fronts), live(fold), live(ways)
    bare = not ways and not [t for t in things if not _checked(mp, t[2])] and not any(_untried_there(mp, e) for e in best.values())  # nothing to take and nothing to test: the room's own edge is all that is left
    rim = ("rim", "walk the edge of the room: no way out is known yet", None, "measured") if bare and mp.rim() and okey("rim", None, s) not in skip else None
    if explore and okey("explore", None, s) in skip: explore = None
    if rest and fronts:  # an unmatched lead only orders the frontiers: its compass word first, else the one nearest where it was read
        l = rest[0]; w = next((COMPASS_WORDS[x] for x in re.findall(r"[a-z]+", l["quote"].lower()) if x in COMPASS_WORDS), None); src = l.get("where")
        near = lambda o: _dist(o[2].pos, src["pos"]) if src and src["area"] == mp.area else 0
        fronts.sort(key=lambda o: (o[2].bearing != w, near(o)) if w else near(o))
    places = live(_places(s, {e.to_area for e in best.values()}))
    chosen = [*leads, *exits[:2], *ways, *fronts[:1], *places[:1], *said[:1], *places[1:2], *fronts[1:2], *said[1:]]
    if wide: chosen = [*leads, *exits, *ways, *places, *fronts, *said]
    chosen = list({id(o): o for o in chosen}.values())[:wide or DESTS] + things + fold  # the slots go in this order ...
    listing = [o for group in (leads, exits, ways, places, things, fronts, said, fold) for o in group if any(o is c for c in chosen)]  # ... the listing follows the groups
    for i, o in enumerate(listing, 1): o[2].handle = f"D{i}"
    labelled = {id(o): (o[0], f"{o[2].handle}: {o[1]}", *o[2:]) for o in listing}
    pick = lambda group: [labelled[id(o)] for o in group if id(o) in labelled]
    return pick(leads) + pick(exits) + pick(ways) + pick(places) + pick(things) + pick(fronts), explore, pick(said) + pick(fold), rim


def _key(text): return "".join(c for c in text.upper() if c.isalpha())  # OCR noise ("DE? CANCEL" / "??DE? CANCEL") is one row


def okey(kind, t, s):
    """Which option this is, across decisions and whatever its text says: a destination by its place (a frontier by its bearing), a menu row by its position, explore and buttons by area."""
    if isinstance(t, Dest): return f"{kind} {t.area} {t.bearing or (t.pos, t.dir)}"
    if isinstance(t, dict): return f"{kind} {s.view.layout} {t['row']},{t['col']}"
    if isinstance(t, str): return f"{kind} {t}"  # a single button
    return f"{kind} {s.view.layout}" if kind in ("buttons", "leave", "type") else f"{kind} {s.map.area}"  # buttons keyed by layout, not by the keys pressed (they are chosen after the card is built)


def _build(s, skip, wide):
    buttons = ("buttons", 'press buttons (only if you list "keys" to press, for example ["UP", "A"])', None, "measured")
    k, picks, explore, said, extra, rim = kind(s), [], None, [], [], None
    if k == "menu":
        _, entries = menu(s)
        picks = [("pick", f'pick "{name}"', {"row": ri, "col": ci, "text": name}, "game") for ri, ci, name, _ in entries]
        if keyboard(s): picks = [("type", "type a short name (presses A a few times), then confirm", None, "game")]  # a text-entry screen is one option, not its rows
        if s.watch and s.watch.label(s.view.layout) == "move":  # a move menu: each move can also be used round after round
            picks += [("repeat", f"use {p[2]['text']} until the battle ends or something new appears", p[2], "game") for p in picks if p[0] == "pick" and _key(p[2]["text"])]
        measured = [p for p in picks if okey(p[0], p[2], s) not in skip]
    elif k == "world" and s.map.area:
        measured, explore, said, rim = _world(s, skip, wide); extra = [CELL] if CELLS and not wide and okey("cell", None, s) not in skip else []
    elif k == "picture": measured = [("press", "press A", "A", "measured"), ("press", "press B (back)", "B", "measured")]  # not a place: no cells, no things; B closes it
    else: measured = []
    if k == "world": said = [*said, *([rim] if rim else [])]
    measured = measured[:MAX_OPTIONS - 2 - bool(explore) - len(said) - len(extra)]
    # `said`: a thing that already answered goes after explore: listed first, the decider re-asks it forever
    return [*measured, *([explore] if explore else []), *said, *extra, *([("leave", "leave this menu (B)", None, "measured")] if k == "menu" and okey("leave", None, s) not in skip else []), *([buttons] if okey("buttons", None, s) not in skip else [])]  # explore after the named things: the decider takes the first option on a tie


def options(s, wide=False):
    """The options, ordered by what memory says: untested and productive first, then tried; an option picked 3 or more times with nothing new in its last 3 picks goes last,
    and is left off while at least 2 others remain. A step back's plan comes before all. `wide`: every option, no order (the untested list)."""
    stuck = set() if wide else s.journal.stuck()
    items = _build(s, stuck, wide)
    if len(items) < 2: items = _build(s, set(), wide)
    if not wide:
        picks, plan = s.journal.picks(), getattr(s, "plan", None)
        if plan and plan.where != (s.map.area, s.view.layout): s.plan = plan = None
        todo = [t for t in plan.items if not picks.get(okey(t[0], t[2], s))] if plan else []
        if plan and not todo: s.plan = None
        mine = {okey(t[0], t[2], s) for t in todo}
        def rank(p):
            i, t = p; k = okey(t[0], t[2], s); got = picks.get(k, [])
            return (k not in mine, k in stuck, t[0] == "buttons", bool(got) and not got[-1], i)
        items = [t for _, t in sorted(enumerate([*todo, *(t for t in items if okey(t[0], t[2], s) not in mine)]), key=rank)]
        last = [t for t in items if t[0] == "buttons"] + [t for t in items if t[0] == "cell"]  # the grid pick goes after everything (the decider named the corner of the picture 24 times of 24)
        frozen_keys = [("press", f"press {k} (nothing on the screen has changed for {FROZEN} decisions)", k, "measured") for k in FREEZE_KEYS
                       if frozen(s) and k not in {x for e in s.journal.entries[-FROZEN:] for x in e.get("keys", [])} and not any(t[0] == "press" and t[2] == k for t in items)]  # frozen: each button not pressed in FROZEN decisions is an option of its own, first
        items = [*frozen_keys, *(t for t in items if t[0] not in ("buttons", "cell"))][:MAX_OPTIONS - len(last)] + last
        marks = getattr(s, "refused", {})
        def stopped(t): return next((r["said"] for r in (marks.get((okey(t[0], t[2], s), s.map.area)),) if r), None)
        if marks:  # an option the game stopped keeps its place in the listing but goes after every option it did not stop, saying why
            open_, shut = [], []
            for t in items:
                why = stopped(t)
                (shut if why else open_).append((t[0], f'{t[1]} (the game stopped this: "{why}")', *t[2:]) if why else t)
            items = [*open_, *shut]
        d = 0
        for i, t in enumerate(items):  # handles follow the listing
            if isinstance(t[2], Dest) and t[2].handle: d += 1; t[2].handle = f"D{d}"; items[i] = (t[0], re.sub(r"^D\d+: ", f"D{d}: ", t[1]), *t[2:])
        goal = getattr(s, "goal_key", "")  # the option that reaches what the focus quest points at says so
        if goal: items = [(t[0], f"{t[1]} (for your goal)", *t[2:]) if okey(t[0], t[2], s) == goal else t for t in items]
    u = getattr(s, "unreached", None)
    if u and u[0] == s.map.area and u[1] == tuple(s.map.pos):  # the picks that did not work from here
        items = [(o[0], o[1] + f" ({', '.join(u[2])} cannot be reached)", *o[2:]) if o[0] == "cell" else o for o in items]
    return [Option(n, *o) for n, o in enumerate(items, 1)]


def frozen(s):
    """The last FROZEN decisions all changed no pixel of the screen."""
    e = s.journal.entries[-FROZEN:]
    return len(e) == FROZEN and all(x.get("still") for x in e)


def untested(s):
    """[(kind, text, target, source)] never picked, for the step back: every option here; none left: the nearest places with untested edges; none: back to where the oldest open lead was read."""
    picks, mp = s.journal.picks(), s.map
    near = know.lead_areas(s)  # untested items in the place where an open lead's target stands come first
    here = [(o.kind, o.text, o.target, o.source) for o in options(s, wide=True) if o.kind != "buttons" and not picks.get(okey(o.kind, o.target, s))]
    here.sort(key=lambda t: not (isinstance(t[2], Dest) and t[2].area in near and t[0] in ("thing", "guess", "talk")))
    if here or kind(s) != "world" or not mp.area: return here
    out = []
    for a in mp.areas.values():
        trip = mp.trip(a.id) if a.id != mp.area else None
        if not trip: continue
        entry = mp.edges[trip[1][-1]].to_pos if trip[1] else None
        if (n := len(mp.untried(a.id, start=entry))) and not picks.get(f"place {a.id} (None, None)"):
            out.append((trip[0], ("place", f"go to {_label(a) or a.id} ({a.id}; {len(trip[1])} areas away, {trip[0]} steps): {n} untested edges there", Dest("place", a.id, name=_label(a) or a.id), "measured")))
    if out: return [o for _, o in sorted(out, key=lambda p: p[0])][:5]
    old = next((l for l in getattr(s, "objectives", []) if l["status"] == "open" and l.get("where")), None)
    w = old and old["where"]
    return [("place", f'go back to where you read "{old["quote"][:60]}" to read it again', Dest("place", w["area"], tuple(w["pos"]), w["facing"], name="where you read it", lead=old["id"]), "measured")] if w else []


def tried(s, o, picks):
    """' (tried 4 times, nothing new the last 3)' for an option picked before; `picks`: journal.picks(cells=True). Ground explored is not something new: 'explored only'."""
    got = picks.get(okey(o.kind, o.target, s))
    if not got: return ""
    m = next((i for i, g in enumerate(reversed(got)) if g[0]), len(got))
    return f" (tried {len(got)} time{'s' * (len(got) > 1)}, " + ("gave something new last time)" if m == 0 else "explored only)" if got[-1][1] else f"nothing new the last {m})" if m > 1 else "nothing new)")


def turned_lines(s):
    """One line per exit of this area whose presses turned the player back with a text (at most 2, the nearest first), last on the card."""
    mp = s.map
    es = sorted((e for e in mp.edges.values() if e.area == mp.area and mp.turned(e.area, e.pos, e.dir)), key=lambda e: _dist(e.pos, mp.pos))[:2]
    return [f'{COMPASS[e.dir]} exit: turned back ("{" ".join(e.back.split())[:70]}")' for e in es]


def card(s, options):
    last = s.texts[-1].replace("\n", " / ")[:120] if s.texts else None
    read = s.step - getattr(s, "text_at", s.step)
    picks, plan = s.journal.picks(cells=True), getattr(s, "plan", None)
    tail = ["Options:", *(f"{o.n}. {o.text[:230]}{tried(s, o, picks)}" for o in options)]
    journal = [l[:170] for l in s.journal.lines(6)]
    objs = know.lead_lines(s)
    where, kn, ppl = know.where(s), know.known(s), know.people(s)
    know_lines, near_line = ["What you know:", *kn] if kn else [], ["Near you: " + "; ".join(ppl)] if ppl else []
    order = getattr(s, "order", None)
    if order:
        goal, trip = order.option.target, s.map.trip(order.option.target.area)
        order_line = f"Standing order: to {goal.name or goal.kind}, {len(trip[1]) if trip else 0} legs left"
    while True:
        n = plan and sum(okey(o.kind, o.target, s) in {okey(x[0], x[2], s) for x in plan.items} for o in options)
        head = [f"You are {getattr(s, 'name', '') or 'the player'}.", *([f"The screen has not changed for {FROZEN} decisions. The game may be frozen."] if options and frozen(s) else []), f"Where: {where}.", *([s.status] if s.status and (kind(s) != "menu" or s.layouts.get(s.view.layout) == "battle") else []), f"Goal: {(getattr(s, 'story', '') or s.goal)[:150]}", *([s.quest_line] if getattr(s, "quest_line", "") else []), *([order_line] if order else [])]
        head += objs + know_lines + near_line
        if n: head.append(f"Plan (stepped back): {plan.why} Options 1-{n} are the plan.")
        if journal: head += ["Last decisions:", *journal]
        if last: head.append(f'Last text read {read} decisions ago: "{last}"')
        head += turned_lines(s)
        text = "\n".join([*head, *tail])
        if len(text) <= CARD_CAP: return text
        # under the cap: the oldest journal lines go first (the last KEEP decisions stay), then "Near you", then "What you know", and only then leads (the oldest shown first)
        if len(journal) > KEEP: journal = journal[1:]
        elif near_line: near_line = []
        elif know_lines: know_lines = []
        elif objs: objs = objs[:-1]
        else: return text


def target(o, s):
    """The structured target a trace row records: an edge [area, cell, dir], a thing or place [area, cell], a menu row [layout, text]; None for explore and buttons."""
    t = o.target
    if isinstance(t, Dest): return [t.area, list(t.pos), t.dir] if t.pos is not None and t.dir and t.kind != "place" else [t.area, t.pos and list(t.pos)]
    return [s.view.layout, t["text"]] if o.kind in ("pick", "repeat") else None


def grid(frame, k=3):
    """The frame enlarged `k` times with every cell labelled by column letter and row number."""
    img = frame.convert("RGB").resize((frame.width * k, frame.height * k)); draw = ImageDraw.Draw(img)
    for c in range(COLS):
        for r in range(ROWS): draw.rectangle((c * 16 * k, r * 16 * k, (c + 1) * 16 * k, (r + 1) * 16 * k), outline="red"); draw.text((c * 16 * k + 2, r * 16 * k + 2), f"{chr(65 + c)}{r + 1}", fill="red")
    return img
