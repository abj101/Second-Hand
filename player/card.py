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

KINDS = ("explore", "exit", "talk", "guess", "frontier", "thing", "place", "pick", "repeat", "type", "buttons")
DEST = KINDS[1:7]  # the kinds that name a destination: one mechanism (act.travel) carries them out
MAX_OPTIONS, MAX_GUESSES, CARD_CAP, KEEP, DESTS = 9, 3, 1500, 3, 5  # KEEP: the last decisions the card never drops; DESTS: destination options at most
COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}
CURSOR = "▶"  # the menu cursor glyph; the letter table is seeded with its hash (it is never learned from the teacher: Letters.learn skips cursors)
GUESSABLE = ("door", "stairs", "person", "object", "sign")


@dataclass
class Option:
    n: int; kind: str; text: str; target: object; source: str


@dataclass
class Dest:
    """Where an option goes. exit/talk/guess: the edge (pos, dir) of `area`; thing/place: the cell `pos` (None: anywhere in `area`), facing `dir` there; frontier: untried edges on `bearing`."""
    kind: str; area: str; pos: tuple | None = None; dir: str | None = None; bearing: str | None = None; name: str = ""; handle: str = ""; lead: str = ""  # lead: the id of the lead this destination serves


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
    """'world', 'menu' (a choice is on screen) or 'text' (a box with nothing to choose: carry_out advances it, the decider never sees it)."""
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


def _guessed(s):
    """Untried edges whose look ahead the teacher guessed to be a door, stairs, person, object or sign and nothing has tested yet, nearest first, one per cell ahead.
    Read from the guess rows themselves: a migrated measured 'wall' (a person bumped into) outranks the guess in LookTable.label, but the guess is what tells a person from a wall."""
    mp = s.map; cells = mp.areas[mp.area].cells; out, seen = [], set()
    for steps, at, d in mp.untried():
        n = (at[0] + DELTA[d][0], at[1] + DELTA[d][1]); look = cells.get(n)
        if look is None or n in seen or any((e := mp.edges.get((mp.area, (n[0] - x, n[1] - y), k))) and (e.asked or e.tally["moved"]) for k, (x, y) in DELTA.items()): continue  # tested from some side
        g = next((r for r in reversed(s.looks.kinds.get(look, [])) if r.get("source") == "guess"), None)
        kind = g["label"].removeprefix("kind:") if g else None
        if kind in GUESSABLE and not (kind in ("door", "stairs") and any((e := s.looks.expect(look, x)) and e[0] == "moved" for x in DELTA)):
            seen.add(n); out.append(SimpleNamespace(pos=at, dir=d, kind=kind, steps=steps))
    return out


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


def _things(s, skip):
    """The nearest person or thing the records know, named by record (name or caption, how sure); an unnamed one guessed to be a named one is offered as that guess."""
    for rec, t, steps, word in know.near(s):
        if tuple(t.pos) in skip: continue
        text, name, source = know.thing_text(s, rec, steps, word)
        return [("thing", text, Dest("thing", t.area, tuple(t.pos), name=name), source)]
    return []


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
    """(measured, guesses, explore, said): at most DESTS destination options with handles D1... in listing order, and `explore`. `skip`: option keys left off; `wide`: no caps (the step back's untested list)."""
    mp = s.map; here = mp.pos
    live = lambda group: [o for o in group if okey(o[0], o[2], s) not in skip]
    explore = ("explore", f"look around here ({len(left)} untried left): bump and press A on everything untried; stops on a cut or a menu", None, "measured") if (left := mp.untried()) else None
    best, exits, said, guesses, fronts = {}, [], [], [], []  # best: one exit per (way, place it leads to): the edge with the most cuts, then the nearest
    for e in mp.exits(mp.area):  # a cut after A (a battle, a scripted warp) is not an exit one can walk through
        k = (e.to_area, e.dir)
        if e.dir in COMPASS and e.n >= best.get(k, e).n: best[k] = e
    for e in sorted(best.values(), key=lambda e: _dist(e.pos, here))[:wide or 2]:
        to = mp.region(e.to_area, e.to_pos) or e.to_area
        exits.append(("exit", f"take the exit {COMPASS[e.dir]} at {_dist(e.pos, here)} steps away, to {to} ({e.to_area}; {_untried_there(mp, e) or 'nothing'} untried there; cut {e.n} of {e.tries} presses{ago(mp, e.to_area)}"
                              + (f"; failed {e.failed} times" if e.failed else "") + ")", Dest("exit", e.area, e.pos, e.dir, name=to), e.source))
    src = {(l["where"]["area"], tuple(l["where"]["pos"]), l["where"]["facing"]) for l in getattr(s, "objectives", []) if l.get("where")}  # a source a shown lead came from keeps its own line
    heard = [e for e in mp.edges.values() if e.area == mp.area and e.asked["text"]]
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
    for g in _guessed(s)[:wide or MAX_GUESSES]:
        guesses.append(("guess", f"possible {g.kind} (a guess from its look, untested), {g.steps} steps away: bump it and press A", Dest("guess", mp.area, g.pos, g.dir), "guess"))
    for d, group in sorted(mp.frontier().items(), key=lambda p: p[1][0]):
        fronts.append(("frontier", f"go to the frontier {COMPASS[d]} of here: {len(group)} untried edge{'s' * (len(group) > 1)}, nearest {group[0][0]} steps", Dest("frontier", mp.area, group[0][1], group[0][2], d, f"the frontier {COMPASS[d]}"), "measured"))
    exits, said, guesses, fronts, fold = live(exits), live(said), live(guesses), live(fronts), live(fold)
    if explore and okey("explore", None, s) in skip: explore = None
    leads, rest = _leads(s)
    if rest and fronts:  # an unmatched lead only orders the frontiers: its compass word first, else the one nearest where it was read
        l = rest[0]; w = next((COMPASS_WORDS[x] for x in re.findall(r"[a-z]+", l["quote"].lower()) if x in COMPASS_WORDS), None); src = l.get("where")
        near = lambda o: _dist(o[2].pos, src["pos"]) if src and src["area"] == mp.area else 0
        fronts.sort(key=lambda o: (o[2].bearing != w, near(o)) if w else near(o))
    places = _places(s, {e.to_area for e in best.values()})
    aimed = {(o[2].pos[0] + DELTA[o[2].dir][0], o[2].pos[1] + DELTA[o[2].dir][1]) for o in guesses + said}
    things = live(_things(s, aimed)); places = live(places)
    chosen = [*leads, *(guesses[:2] if rest else ()), *(fronts[:1] if rest else ()), *exits[:2], *guesses[:1], *fronts[:1], *places[:1], *said[:1], *places[1:2], *guesses[1:2], *fronts[1:2], *guesses[2:3], *things, *said[1:]]
    if wide: chosen = [*leads, *exits, *places, *fronts, *things, *guesses, *said]
    chosen = list({id(o): o for o in chosen}.values())[:wide or DESTS] + fold  # the slots go in this order ...
    listing = [o for group in (leads, exits, places, *((guesses, fronts) if rest else (fronts,)), things, *(() if rest else (guesses,)), said, fold) for o in group if any(o is c for c in chosen)]  # ... the listing follows the groups
    for i, o in enumerate(listing, 1): o[2].handle = f"D{i}"
    labelled = {id(o): (o[0], f"{o[2].handle}: {o[1]}", *o[2:]) for o in listing}
    pick = lambda group: [labelled[id(o)] for o in group if id(o) in labelled]
    if rest and fronts: return pick(leads) + pick(exits) + pick(places) + pick(guesses) + pick(fronts) + pick(things), [], explore, pick(said) + pick(fold)  # a lead's target not seen yet: untested people and doors before bare frontiers
    return pick(leads) + pick(exits) + pick(places) + pick(fronts) + pick(things), pick(guesses), explore, pick(said) + pick(fold)


def _key(text): return "".join(c for c in text.upper() if c.isalpha())  # OCR noise ("DE? CANCEL" / "??DE? CANCEL") is one row


def okey(kind, t, s):
    """Which option this is, across decisions and whatever its text says: a destination by its place (a frontier by its bearing), a menu row by its position, explore and buttons by area."""
    if isinstance(t, Dest): return f"{kind} {t.area} {t.bearing or (t.pos, t.dir)}"
    if isinstance(t, dict): return f"{kind} {s.view.layout} {t['row']},{t['col']}"
    return f"{kind} {s.view.layout}" if kind in ("buttons", "leave", "type") else f"{kind} {s.map.area}"  # buttons keyed by layout, not by the keys pressed (they are chosen after the card is built)


def _build(s, cells, skip, wide):
    buttons = ("buttons", 'press buttons (only if you list "keys" to press, for example ["UP", "A"])', None, "measured")
    k, picks, explore, said = kind(s), [], None, []
    if k == "menu":
        _, entries = menu(s)
        picks = [("pick", f'pick "{name}"', {"row": ri, "col": ci, "text": name}, "game") for ri, ci, name, _ in entries]
        if keyboard(s): picks = [("type", "type a short name (presses A a few times), then confirm", None, "game")]  # a text-entry screen is one option, not its rows
        if s.watch and s.watch.label(s.view.layout) == "move":  # a move menu: each move can also be used round after round
            picks += [("repeat", f"use {p[2]['text']} until the battle ends or something new appears", p[2], "game") for p in picks if p[0] == "pick" and _key(p[2]["text"])]
        measured, guesses = [p for p in picks if okey(p[0], p[2], s) not in skip], []
    elif k == "world" and s.map.area: measured, guesses, explore, said = _world(s, skip, wide)
    else: measured, guesses = [], []
    if cells and k == "world" and s.map.area: measured, guesses, explore, said = cell_options(s), [], None, []
    measured = measured[:MAX_OPTIONS - 1 - bool(explore)]
    # `said`: a thing that already answered goes after explore: listed first, the decider re-asks it forever
    guesses = guesses[:min(MAX_GUESSES, MAX_OPTIONS - 1 - bool(explore) - len(measured))]
    return [*measured, *guesses, *([explore] if explore else []), *said, *([("leave", "leave this menu (B)", None, "measured")] if k == "menu" and okey("leave", None, s) not in skip else []), *([buttons] if okey("buttons", None, s) not in skip else [])]  # explore after the named things: the decider takes the first option on a tie


def options(s, cells=False, wide=False):
    """The options, ordered by what memory says: untested and productive first, then tried; an option picked 3 or more times with nothing new in its last 3 picks goes last,
    and is left off while at least 2 others remain. A step back's plan comes before all. `wide`: every option, no order (the untested list)."""
    stuck = set() if wide else s.journal.stuck()
    items = _build(s, cells, stuck, wide)
    if len(items) < 2: items = _build(s, cells, set(), wide)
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
        last = [t for t in items if t[0] == "buttons"]
        items = [t for t in items if t[0] != "buttons"][:MAX_OPTIONS - len(last)] + last
        d = 0
        for i, t in enumerate(items):  # handles follow the listing
            if isinstance(t[2], Dest) and t[2].handle: d += 1; t[2].handle = f"D{d}"; items[i] = (t[0], re.sub(r"^D\d+: ", f"D{d}: ", t[1]), *t[2:])
    return [Option(n, *o) for n, o in enumerate(items, 1)]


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
        head = [f"Where: {where}.", *([s.status] if s.status and (kind(s) != "menu" or s.layouts.get(s.view.layout) == "battle") else []), f"Goal: {(getattr(s, 'story', '') or s.goal)[:150]}", *([order_line] if order else [])]
        head += objs + know_lines + near_line
        if n: head.append(f"Plan (stepped back): {plan.why} Options 1-{n} are the plan.")
        if journal: head += ["Last decisions:", *journal]
        if last: head.append(f'Last text read {read} decisions ago: "{last}"')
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


def cell_options(s):
    """Experiment p1c: screen cells as destinations ('walk to cell C4'; the picture carries the grid): the farthest routable cell in each direction, then the three nearest things on screen."""
    mp, cells = s.map, []
    for dx, dy in DELTA.values():
        cells += next(([(c, r)] for i in range(4, 0, -1) for c, r in [(PLAYER[0] + dx * i, PLAYER[1] + dy * i)] if 0 <= c < COLS and 0 <= r < ROWS and mp.route(mp._cell(c, r))), [])
    for t in sorted(mp.things(), key=lambda t: _dist(t.pos, mp.pos))[:3]:
        c, r = t.pos[0] - mp.pos[0] + PLAYER[0], t.pos[1] - mp.pos[1] + PLAYER[1]
        if 0 <= c < COLS and 0 <= r < ROWS and (c, r) not in cells: cells.append((c, r))
    return [("place", f"walk to cell {chr(65 + c)}{r + 1}", Dest("place", mp.area, mp._cell(c, r)), "measured") for c, r in cells]


def grid(frame, k=3):
    """The frame enlarged `k` times with every cell labelled by column letter and row number."""
    img = frame.convert("RGB").resize((frame.width * k, frame.height * k)); draw = ImageDraw.Draw(img)
    for c in range(COLS):
        for r in range(ROWS): draw.rectangle((c * 16 * k, r * 16 * k, (c + 1) * 16 * k, (r + 1) * 16 * k), outline="red"); draw.text((c * 16 * k + 2, r * 16 * k + 2), f"{chr(65 + c)}{r + 1}", fill="red")
    return img
