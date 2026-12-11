"""The situation card and its options: only measured and game facts become options; at most 3 guesses, worded as guesses; `buttons` last."""
from collections import Counter
import re
from dataclasses import dataclass

from PIL import ImageDraw

from bench.executor import DELTA
from player import know
from player.map import LABELLED, WALK
from player.senses import COLS, ROWS

KINDS = ("explore", "exit", "talk", "frontier", "thing", "place", "cell", "pick", "repeat", "type", "buttons", "press", "rim", "go", "step", "use")
ACTS = ("go", "step", "use")  # world actions that carry their own arguments (x, y / dir, n / dir): one fixed option each, never left off, keyed by area only
DEST = KINDS[1:6]  # the kinds that name a destination: one mechanism (act.travel) carries them out
MAX_OPTIONS, CARD_CAP, KEEP = 16, 2400, 3  # CARD_CAP: room for the map, which is never cut; KEEP: the last decisions the card never drops
SAID = 8  # the game's last texts the state quotes
STATE_CAP = 9000  # the state text (`state`, --free), about 3,500 tokens: its map is never cut
CELL = ("cell", "walk to a cell on the grid and press A (give \"cell\": a letter and a number from the gridded picture)", None, "measured")  # for what the code did not list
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


def _label(a):
    """What the player can call an area: the name game text gave it, else the commonest region name on its cells, else what it looks like."""
    region = Counter(a.names.values()).most_common(1)
    return a.name or (region[0][0] if region else None) or (f'the place that looks like "{a.caption}"' if a.caption else None)


def _leads(s):
    """(destinations, unmatched): an open lead whose target the records name and have seen becomes a destination (first in the listing); the rest (named but not seen yet, or unnamed) wait for the frontier ordering."""
    out, rest = [], []
    for l in getattr(s, "objectives", []):
        if l["status"] != "open": continue
        d, _ = know.resolve(l, s)
        if not d or (d.area == s.map.area and d.pos is None): rest.append(l); continue
        out.append((d.kind, f"go to {d.name} (lead {l['id']}; {d.steps} steps)", Dest(d.kind, d.area, d.pos, name=d.name, lead=l["id"]), "measured"))
    return out, rest


GO = ("go", 'go: walk to a cell of the map (add "x" and "y"); a way-out letter takes you through it', None, "measured")
STEP = ("step", 'step: walk "n" steps (1-9) in "dir" (UP, DOWN, LEFT or RIGHT); stops at a wall, a text or a new place', None, "measured")
USE = ("use", 'use: face "dir" and press A once (talk, read or check what is there)', None, "measured")


def _actions(s):
    """A world screen's options: the leads the records can reach, each known way out by its map letter, then go, step, use and explore. The map (Map.ascii) is drawn here, so
    the letters match it."""
    mp = s.map; mp.ascii()
    name = lambda e: mp.region(e.to_area, e.to_pos) or mp.areas[e.to_area].name or e.to_area
    exits = [("exit", f"take way out {l} on the map, " + (f"back to {name(e)} (been there)" if e.to_area in mp.left else f"to {name(e)}"), Dest("exit", e.area, e.pos, e.dir, name=name(e)), e.source)
             for l, e in (mp.shown or {}).get("exits", {}).items()]
    left = mp.untried(); rim = [] if left else mp.rim()
    explore = [("explore", f"explore: walk the unknown parts of this place ({len(left)} untried edges): moves only, never presses A", None, "measured")] if left else \
              [("explore", f"explore: walk the edge of this place, pressing toward each side never tried ({len(rim)} edges, odd-looking cells first): moves only, never presses A", None, "measured")] if rim else []
    return [*_leads(s)[0], *exits, *crossings(s), *named_things(s), GO, STEP, USE, *explore]


def named_things(s):
    """A talk option per named person, object or sign on the shown map, nearest first, at most 4: stand on the reachable cell beside it nearest the player and press A facing it."""
    mp = s.map; sh = mp.shown
    if not sh: return []
    ax, ay = sh["origin"]; out = []
    for c in sorted(sh["glyphs"], key=lambda c: _dist(c, mp.pos)):
        k = mp.kind(mp.area, c)
        if k[0] not in ("person", "object", "sign") or k[1] == "contradicted": continue
        beside = [(_dist(n, mp.pos), n, d) for d, (dx, dy) in DELTA.items() if (n := (c[0] - dx, c[1] - dy)) in sh["walk"]]
        if not beside: continue
        _, n, d = min(beside)
        says = "talk to the person" if k[0] == "person" else f"check the {k[0]}"
        out.append(("talk", f"{says} at ({c[0] - ax},{c[1] - ay}): walk next to it, face it, press A", Dest("talk", mp.area, n, d), "measured"))
        if len(out) == 4: break
    return out


CROSS = 2  # crossing options at most: one per '+' cell on the room's edge


def crossings(s):
    """One option per '+' cell (a mat, stairs) at the room's edge: walk onto it, then press once more toward the side that leads off the room and was never pressed from there.
    Code picks the cell and the direction (a look that cut that way before first, then the nearest edge of the floor); the model picks the number. Cells a cut landed on (the way back) and the cell of the same look beside one (the other half of that mat) are left out."""
    mp = s.map; sh = mp.shown
    if not sh: return []
    walk, back, (ax, ay) = sh["walk"], mp.arrivals(mp.area), sh["origin"]
    xs, ys = [c[0] for c in walk], [c[1] for c in walk]
    out = []
    for c in sorted(sh["rare"], key=lambda c: _dist(c, mp.pos)):
        if any(_dist(c, b) <= 1 and mp._look(mp.area, c) == mp._look(mp.area, b) for b in back) or not (c in walk or any((c[0] + dx, c[1] + dy) in walk for dx, dy in DELTA.values())): continue  # stairs nothing stood on yet are walked onto as a route's last step
        sides = []
        for d, (dx, dy) in DELTA.items():
            ahead = (c[0] + dx, c[1] + dy)
            if ahead in walk or mp.shut(mp.area, c, d) or mp.turned(mp.area, c, d) or (e := mp.edges.get((mp.area, c, d))) and e.tries: continue
            edge = {"UP": c[1] - min(ys), "DOWN": max(ys) - c[1], "LEFT": c[0] - min(xs), "RIGHT": max(xs) - c[0]}[d]  # cells between it and the floor's edge that way
            if edge == 0: sides.append((not mp.maybe_out(mp.area, c, d), d))
        if not sides: continue
        d = min(sides)[1]; at = f"({c[0] - ax},{c[1] - ay})"
        hint = "; that look led out of a place when walked into this way before" if mp.maybe_out(mp.area, c, d) else ""
        on = "you are on it, so " if c == tuple(mp.pos) else "walk onto it, then "
        out.append(("exit", f"try the + at {at}: {on}keep walking {d} past the edge of the place (never tried from there{hint})", Dest("exit", mp.area, c, d, name=f"the + at {at}"), "measured"))
    return out[:CROSS]


def exit_at(shown, at):
    """The lettered way out whose far cell is `at` on the last map (Map.ascii), or None."""
    return next((e for e in (shown or {}).get("exits", {}).values() if (e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) == tuple(at)), None)


def blocked(s, at):
    """What stands on `at` that a walk cannot enter ('wall', 'person', ...), or None: a cell bumped every time, or believed to be a kind the player cannot walk onto. An unknown cell is not blocked: the route decides."""
    kind = s.map.believe(s.map.area, at)[0]
    known = kind not in (*WALK, "unknown")
    if known or at in (s.map.shown or {}).get("bumped", ()): return kind if known else "wall"
    return None


def beside(s, at):
    """The cell beside `at` (up, down, left, right) the player reaches over known ground by the cheapest route, the player's own cell included; None when none is reachable."""
    reach = s.map._search(s.map.area, avoid=(tuple(at),))[1]
    near = [(reach[n], n) for n in ((at[0] + dx, at[1] + dy) for dx, dy in DELTA.values()) if n in reach]
    return min(near)[1] if near else None


def act_text(k, a):
    """What a chosen world action did, for the journal: 'go to (3,7)', 'step DOWN 2', 'use facing UP'."""
    return {"go": f"go to ({a.get('x')},{a.get('y')})", "step": f"step {a.get('dir')} {a.get('n')}", "use": f"use facing {a.get('dir')}"}[k]


def act_key(s, k, a):
    """Which go, step or use this is: the kind, the area and the cell it heads for (go: the map cell; step: where n steps lead; use: the cell faced), so the journal counts each target apart."""
    mp = s.map; p = tuple(mp.pos)
    if k == "go" and mp.shown and isinstance(a.get("x"), int) and isinstance(a.get("y"), int): x0, y0 = mp.shown["origin"]; at = (x0 + a["x"], y0 + a["y"])
    elif k in ("step", "use") and a.get("dir") in DELTA: n = a.get("n", 1) if k == "step" and isinstance(a.get("n"), int) else 1; at = (p[0] + DELTA[a["dir"]][0] * n, p[1] + DELTA[a["dir"]][1] * n)
    else: at = None
    return f"{k} {mp.area} {at}"


def dead_ends(s):
    """[(last journal entry, picks)] of the go / step / use targets picked 3 or more times with nothing new in the last 3 (Journal.stuck), most picked first, at most 3."""
    stuck, picks, last = s.journal.stuck(), s.journal.picks(), {}
    for e in s.journal.entries:
        if e.get("key") in stuck and e["key"].split(" ", 1)[0] in ACTS: last[e["key"]] = e
    return sorted(((e, len(picks[k])) for k, e in last.items()), key=lambda p: -p[1])[:3]


def args(s, option, data, loop=True):
    """'' when a world action's arguments can run here, else why not (sent back to the decider once). Only what cannot run is refused: a cell off the map, bumped every time,
    or with no known way there, a bad direction or count. A wall believed only from its look is not refused: pressing tests it."""
    if option.kind not in ACTS: return ""
    d = data.get("dir")
    if loop and act_key(s, option.kind, data) in s.journal.stuck(): return f"{act_text(option.kind, data)} was tried 3 or more times with nothing new; pick another target or another option."  # the loop breaker for go / step / use
    if option.kind in ("step", "use") and d not in DELTA: return 'dir must be UP, DOWN, LEFT or RIGHT.'
    shown = s.map.shown
    if option.kind == "step":
        n = data.get("n")
        return "" if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= 9 else "n must be a number of steps from 1 to 9."  # a step that bumped before still runs: a person moves, a press re-measures (one60_2 lost 12 decisions to this refusal)
    if option.kind == "go":
        x, y = data.get("x"), data.get("y")
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y)): return 'go needs "x" and "y": numbers from the map.'
        (x0, y0), ((lx, hx), (ly, hy)) = shown["origin"], shown["range"]
        if not (lx <= x <= hx and ly <= y <= hy): return f"({x},{y}) is off the map: x is {lx} to {hx}, y is {ly} to {hy}."
        at = (x0 + x, y0 + y); g = shown["glyphs"].get(at)
        if at == tuple(s.map.pos): return f"you are already at ({x},{y})."
        if exit_at(shown, at): return ""  # a way-out letter: the walk goes through it
        if blocked(s, at): return "" if beside(s, at) else f"nothing beside ({x},{y}) is reachable yet."  # a wall, a person: the walk goes beside it (act.to)
        if s.map.route(at) is None: return f"no known way to ({x},{y}) yet: no floor you can reach touches it. Pick a cell next to floor, or step toward it."
    return ""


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
    elif k == "world" and s.map.area: measured = _actions(s)  # every option here is open each decision: repeats are shown on the journal lines, not left off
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
            i, t = p; k = okey(t[0], t[2], s); got = [] if t[0] in ACTS else picks.get(k, [])  # the world actions keep their place: one key per area says nothing of where each went
            return (k not in mine, k in stuck and t[0] not in ACTS, t[0] == "buttons", bool(got) and not got[-1], i)
        items = [t for _, t in sorted(enumerate([*todo, *(t for t in items if okey(t[0], t[2], s) not in mine)]), key=rank)]
        last = [t for t in items if t[0] == "buttons"] + [t for t in items if t[0] == "cell"]  # the grid pick goes after everything (the decider named the corner of the picture 24 times of 24)
        frozen_keys = [("press", f"press {k} (nothing on the screen has changed for {FROZEN} decisions)", k, "measured") for k in FREEZE_KEYS
                       if frozen(s) and k not in {x for e in s.journal.entries[-FROZEN:] for x in e.get("keys", [])} and not any(t[0] == "press" and t[2] == k for t in items)]  # frozen: each button not pressed in FROZEN decisions is an option of its own, first
        items = [*frozen_keys, *(t for t in items if t[0] not in ("buttons", "cell"))][:MAX_OPTIONS - len(last)] + last
        marks = getattr(s, "refused", {})
        def stopped(t): return None if t[0] in ACTS else next((r["said"] for r in (marks.get((okey(t[0], t[2], s), s.map.area)),) if r), None)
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
    if kind(s) == "world" and mp.area:  # the room view: the step back chooses among the concrete moves code can build here
        return [o for o in _actions(s) if o[0] in ("exit", "explore") and not picks.get(okey(o[0], o[2], s))]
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
    got = None if o.kind in ACTS else picks.get(okey(o.kind, o.target, s))  # a go or a step is one key per area: the journal lines say where each one went
    if not got: return ""
    m = next((i for i, g in enumerate(reversed(got)) if g[0]), len(got))
    return f" (tried {len(got)} time{'s' * (len(got) > 1)}, " + ("gave something new last time)" if m == 0 else "explored only)" if got[-1][1] else f"nothing new the last {m})" if m > 1 else "nothing new)")


def turned_lines(s):
    """One line per exit of this area whose presses turned the player back with a text (at most 2, the nearest first), last on the card."""
    mp = s.map
    es = sorted((e for e in mp.edges.values() if e.area == mp.area and mp.turned(e.area, e.pos, e.dir)), key=lambda e: _dist(e.pos, mp.pos))[:2]
    return [f'{COMPASS[e.dir]} exit: turned back ("{" ".join(e.back.split())[:70]}")' for e in es]


def world_card(s, options):
    """A world screen whose options include go / step / use: the card carries the map."""
    return kind(s) == "world" and s.map.area and any(o.kind in ACTS for o in options)


PICTURE_LINE = "The picture is the current screen; each cell is labelled with its x,y on the map below."


def card(s, options, seen=False):
    last = s.texts[-1].replace("\n", " / ")[:120] if s.texts else None
    read = s.step - getattr(s, "text_at", s.step)
    picks, plan = s.journal.picks(cells=True), getattr(s, "plan", None)
    tail = ["Options:", *(f"{o.n}. {o.text[:230]}{tried(s, o, picks)}" for o in options)]
    journal = [l[:170] for l in s.journal.lines(6)]
    objs = know.lead_lines(s)
    world = world_card(s, options)
    where = (s.map.region() or s.map.areas[s.map.area].name or s.map.area) if world else know.where(s)
    kn, ppl = [] if world else know.known(s), [] if world else know.people(s)  # a world card shows the map instead: no captions, only what was measured and what the game said
    know_lines, near_line = ["What you know:", *kn] if kn else [], ["Near you: " + "; ".join(ppl)] if ppl else []
    room = [PICTURE_LINE, s.map.ascii()] if world and seen else [s.map.ascii()] if world else []  # seen: the picture went out with this card (map_grid)
    plan_note = next((e.get("note") for e in reversed(s.journal.entries) if e.get("note") and e["note"] != "continue"), "") if s.journal.entries else ""  # the intent behind the last move
    dead = "; ".join(f"{e['option'][:40]} ({n}x)" for e, n in dead_ends(s)) if world else ""
    order = getattr(s, "order", None)
    if order:
        goal, trip = order.option.target, s.map.trip(order.option.target.area)
        order_line = f"Standing order: to {goal.name or goal.kind}, {len(trip[1]) if trip else 0} legs left"
    while True:
        n = plan and sum(okey(o.kind, o.target, s) in {okey(x[0], x[2], s) for x in plan.items} for o in options)
        head = [f"You are {getattr(s, 'name', '') or 'the player'}.", *([f"The screen has not changed for {FROZEN} decisions. The game may be frozen."] if options and frozen(s) else []), f"Where: {where}.", *([s.status] if s.status and (kind(s) != "menu" or s.layouts.get(s.view.layout) == "battle") else []), f"Goal: {(getattr(s, 'story', '') or s.goal)[:150]}", *([s.quest_line] if getattr(s, "quest_line", "") else []), *([order_line] if order else [])]
        head += [f'The game said: "{t[:100]}"' for t in getattr(s, "told", [])[-1:]]  # an instruction with no name in it ("It's time to go!") is still the game talking
        head += objs + know_lines + near_line + room
        head += [f"Your last plan: {plan_note[:150]}"] if plan_note else []
        head += [f"Tried with nothing new: {dead}. Do something else."] if dead else []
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


def skipped_run(entries):
    """(action text, reason, count) of the action skipped 3 or more times in a row, the most recent such run; else None."""
    run = []
    for e in reversed(entries):
        if e.get("wake") != "skipped" or run and e.get("key") != run[0].get("key"): break
        run.append(e)
    if len(run) < 3: return None
    text, outcome = run[0]["option"], run[0].get("outcome", "")
    return text, outcome.removeprefix(text + ": "), len(run)


def unexplored(mp):
    """'Unexplored: north 14 (nearest 5 steps), east 3 (nearest 2), south 0, west 0': the untried edges of this place by compass direction (frontier)."""
    front = mp.frontier(); parts = []
    for d, word in (("UP", "north"), ("RIGHT", "east"), ("DOWN", "south"), ("LEFT", "west")):
        g = front.get(d, [])
        parts.append(f"{word} {len(g)}" + (f" (nearest {round(g[0][0])} step{'s' * (round(g[0][0]) != 1)})" if g else ""))
    return "Unexplored: " + ", ".join(parts)


def _runs(cells, across):
    """'(4..9,3),(12,3)+1': cells along one side, every one of them, neighbours on the same line joined into a range; a mark ends a range."""
    out, run = [], []
    def flush():
        if not run: return
        (x0, y0, _), (x1, y1, _) = run[0], run[-1]
        out.append(f"({x0},{y0})" if len(run) == 1 else f"({x0},{y0}..{y1})" if across else f"({x0}..{x1},{y0})"); run.clear()
    for x, y, mark in cells:
        if run and not mark and (y == run[-1][1] + 1 and x == run[-1][0] if across else x == run[-1][0] + 1 and y == run[-1][1]): run.append((x, y, mark)); continue
        flush()
        if mark: out.append(f"({x},{y}){mark}")
        else: run.append((x, y, mark))
    flush()
    return ",".join(out)


def outward(mp):
    """'Pressed outward: south: bumped at (2,8),(3,8); never at (-1,8)+,(0,8)+ | ...': per side of the place, the outermost reachable cells (one per column or row) and whether
    a press out of that side was tried there (led out, bumped) or never; '+' marks a cell that looks unlike the rest. Measured, for judging a 'leave by that side' step."""
    reach = mp._search(mp.area, cross=False)[1]
    if not reach or not mp.shown: return ""
    ax, ay = mp.shown["origin"]; rare = mp.shown.get("rare", set()); sides = []
    for d, word in (("UP", "north"), ("DOWN", "south"), ("LEFT", "west"), ("RIGHT", "east")):
        dx, dy = DELTA[d]; edge = {}
        for c in reach:  # the outermost reachable cell of each column (north/south) or row (west/east)
            k = c[0] if dx == 0 else c[1]; v = c[1] * dy + c[0] * dx
            if k not in edge or v > edge[k][1]: edge[k] = (c, v)
        led, bumped, never = [], [], []
        for c, _ in sorted(edge.values(), key=lambda kv: kv[0][::-1] if dx else kv[0]):
            g = mp.shown["glyphs"].get(c, ""); e = mp.edges.get((mp.area, c, d))
            (led if e and e.n else bumped if e and e.tries else never).append((c[0] - ax, c[1] - ay, g if g[:1] == "+" else "+" if c in rare else ""))
        part = [f"{w} at {_runs(cs, dx)}" for w, cs in (("led out", led), ("bumped", bumped), ("never", never)) if cs]
        sides.append(f"{word}: " + "; ".join(part))
    return "Pressed outward: " + " | ".join(sides)


def places(mp):
    """'Places (measured ...)': every place visited, first visit first, with its ways out and where each led, a link marked back when it is the way the place was first
    entered (toward where you started), forward otherwise. The graph Map.trip walks for the go action."""
    if not mp.visits: return []
    order = list(dict.fromkeys(a for _, a in mp.visits))
    parent, prev = {}, None
    for _, a in mp.visits:
        if a not in parent: parent[a] = prev
        prev = a
    short = lambda a: f'{a} "{mp.areas[a].name or mp.areas[a].label or (mp.areas[a].caption or "")[:30] or "no name"}"' + (f" ({mp.areas[a].kind})" if mp.areas[a].kind in ("indoors", "outdoors") else "")
    lines = ['Places and how they connect (measured; {"do":"go","place":"aN"} walks there over these links):']
    for a in order:
        if a not in mp.areas or not mp.areas[a].cells and a != mp.area: continue
        tos = list(dict.fromkeys(e.to_area for e in mp.exits(a) if e.to_area != a))
        links = [f"-> {t} " + ("back, the way you first came in" if t == parent.get(a) else "forward") for t in tos]
        tags = [*(["you started here"] if a == order[0] else []), *(["you are here"] if a == mp.area else [])]
        lines.append(f"  {short(a)}{' [' + ', '.join(tags) + ']' if tags else ''}: " + ("; ".join(links) if links else "no way out found yet")
                     + ("; only known way out leads back" if links and all(t == parent.get(a) for t in tos) else ""))
    return lines



def state(s, seen=False):
    """The text the list decider reads instead of options (`--free`): where, status, goal, what the game said, leads, the screen (the map and its things on a world
    screen, the rows on a menu), the last actions, the plan of the last turn and the repeats the code can see. `seen`: the picture went out with it."""
    k, last = kind(s), s.texts[-1].replace("\n", " / ")[:120] if s.texts else None
    read = s.step - getattr(s, "text_at", s.step)
    world = k == "world" and s.map.area
    if world:  # the place by its name or its measured description, and how often the player has been in it
        n = sum(1 for _, a in s.map.visits if a == s.map.area)
        where = s.map.describe(s.map.area, s.map.pos) + (f", visited {n} time{'s' * (n != 1)}" if n else "")
        circ = s.map.circling()
        circle = [f"Going in circles: {circ[2]} visits between {s.map.describe(circ[0])} and {s.map.describe(circ[1])} with nothing new."] if circ else []
    else: where, circle = know.where(s), []
    objs, journal = know.lead_lines(s), [l[:100] for l in s.journal.lines(8)] if s.journal.entries else []  # 8 lines of 100 characters; the shrink below keeps 3
    recalled, s.recalled = s.recalled, []  # the hits of a recall action: shown once
    own = getattr(s, "own_goal", None)
    goal = [f"Your goal (you set it at decision {own[1]}): {own[0]}"] if own else [f"Goal: {(getattr(s, 'story', '') or s.goal)[:150]}"]
    said = [t.replace("\n", " ")[:100] for t in s.texts[-SAID:]]  # the game's own words, verbatim: nobody else turns them into a goal
    plan_note = next((e["note"] for e in reversed(s.journal.entries) if e.get("note") and e["note"] != "continue"), "")
    dry = s.journal.dry()
    repeats = [f"Your last {dry} actions gave nothing new."] if dry >= 3 else []
    skipped = skipped_run(s.journal.entries)
    if skipped: repeats.append(f"{skipped[0]} was skipped {skipped[2]} times: {skipped[1]}")
    if world:
        room = [PICTURE_LINE] if seen else []
        room += [s.map.ascii(now=s.step), unexplored(s.map), *([o] if (o := outward(s.map)) else []), *places(s.map)]
        ax, ay = s.map.shown["origin"]
        cells = {s.map._cell(c, r) for c in range(COLS) for r in range(ROWS)}  # the map numbers: cell minus origin
        names = getattr(s, "names", {})
        def thing(t):  # the teacher's name when it gave one, else the kind; a tracked sprite with neither is an unnamed sprite
            mk = s.map.shown["glyphs"].get(tuple(t.pos), "").rstrip("?")
            track, at = t.id in s.map.tracked, f"at ({t.pos[0] - ax},{t.pos[1] - ay})" + (f" mark {mk}" if mk[:1].isalpha() or mk[:1] in "+!*" and len(mk) > 1 else "")
            guess, name = " (guess)" if t.source == "guess" and t.kind in LABELLED else "", names.get(f"track:{t.id}" if track else f"look:{t.look}", "")
            if name: return f"{name}{' [' + t.kind + ']' if t.kind in LABELLED else ''} {at}{guess}"
            if track and t.kind is None: return f"unnamed sprite {at}"
            return f"{t.kind if t.kind in LABELLED else 'unknown'} {at}{guess}"
        things = [thing(t) for t in s.map.things() if tuple(t.pos) in cells and t.source != "rare" and not (t.source == "guess" and t.kind in LABELLED)]  # the eyes' guesses are not listed as things: they stay * marks  # tracks and labelled cells only: an odd-looking cell is a '*' on the map, a sprite named 'wall' is unknown
        room += ["Things on screen:", *things] if things else []
    elif k == "menu":
        entries = menu(s)[1]
        other = [t for r in rows(s) if re.search(r"[A-Za-z]", t := " ".join(r.replace("?", " ").split())) and not any(" ".join(e[2].replace("?", " ").split()) in t for e in entries)]
        room = [*(["Screen text:", *(f"  {t}" for t in other[:8])] if other else []), "Menu rows:", *(f'  "{text}"' + (" (cursor)" if cur else "") for _, _, text, cur in entries)]  # the title and the typed field: a name grid looks like any menu without them
    else: room = []

    def text(journal, objs):
        head = [f"You are {getattr(s, 'name', '') or 'the player'}.", f"Where: {where}.", *circle, *([s.status] if s.status and (k != "menu" or s.layouts.get(s.view.layout) == "battle") else []),
                *goal, *([s.quest_line] if getattr(s, "quest_line", "") else [])]
        head += [f'The game said ({read} decisions ago): "{t[:100]}"' for t in getattr(s, "told", [])[-1:]]
        head += [f"What the game said last (oldest first; the last {read} decisions ago):", *(f'  "{t}"' for t in said)] if said else []
        head += objs + room + (["Last actions:", *journal] if journal else [])
        head += ["Recalled:", *recalled] if recalled else []
        head += [f"Your plan last turn: {plan_note[:150]}"] if plan_note else []
        head += repeats
        head += turned_lines(s)
        return "\n".join(head)

    out = text(journal, objs)
    while len(out) > STATE_CAP:  # per section, not one global cut: the map is never cut; recent lines shrink to 3 first, then the leads to 1
        if len(journal) > 3: journal = journal[1:]
        elif len(objs) > 1: objs = objs[:-1]
        else: break
        out = text(journal, objs)
    return out


def map_grid(frame, mp, k=3):
    """The frame enlarged `k` times with every cell labelled by its x,y on the area's map: the numbers `Map.ascii` prints. `grid` when the map has not been drawn."""
    if mp.shown is None: return grid(frame, k)
    img = frame.convert("RGB").resize((frame.width * k, frame.height * k))
    return overlay(img, mp, {(c * 16 * k, r * 16 * k): mp._cell(c, r) for c in range(COLS) for r in range(ROWS)}, k)


def overlay(img, mp, cells, k=3):
    """Draw on `img` (a picture enlarged `k` times): each drawn cell's x,y on the area's map (the numbers `Map.ascii` prints), a tag `->` where a known way out led, an X on a bumped
    cell. `cells`: {pixel origin: map cell} of each drawn cell."""
    ax, ay = mp.shown["origin"]
    draw, at = ImageDraw.Draw(img), {c: p for p, c in cells.items()}
    seen = mp.areas[mp.area].cells
    for (x0, y0), (x, y) in cells.items():
        if (x, y) not in seen and cells is not None and len(cells) > COLS * ROWS: continue  # the place picture's never-seen cells (grey) carry no number
        label = f"{x - ax},{y - ay}"
        draw.rectangle((x0, y0, x0 + 16 * k, y0 + 16 * k), outline=(160, 160, 160))
        draw.rectangle(draw.textbbox((x0 + 1, y0 + 1), label), fill="white"); draw.text((x0 + 1, y0 + 1), label, fill=(200, 0, 0))  # dark red on a white tag: legible on the Game Boy's white ground and dark walls alike
    exits = {(e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]): e.to_area for e in mp.exits(mp.area) if e.dir in DELTA}
    for c in mp.bumped(mp.area):
        if c in at:
            x0, y0 = at[c]; draw.line((x0, y0, x0 + 16 * k, y0 + 16 * k), fill=(200, 0, 0)); draw.line((x0 + 16 * k, y0, x0, y0 + 16 * k), fill=(200, 0, 0))
    tags = {c: "<-" + (mp.areas[a].name or mp.areas[a].label or a)[:10] for c, a in mp.way_in(mp.area).items()}  # where the player came in: the landing and the door behind it
    tags.update({c: "->" + (mp.areas[to].name or mp.areas[to].label or to)[:10] for c, to in exits.items()})
    for c, tag in tags.items():
        if c in at:
            x0, y0 = at[c]
            draw.rectangle(draw.textbbox((x0 + 1, y0 + 16 * k - 11), tag), fill="white"); draw.text((x0 + 1, y0 + 16 * k - 11), tag, fill=(0, 0, 200))
    mid = lambda c: (at[c][0] + 8 * k, at[c][1] + 8 * k)
    stood = mp.areas[mp.area].stood
    for c, n in stood.items():  # heat: a blue dot, bigger the more times the player stood there
        if c in at: r = min(2 + n, 3 * k); draw.ellipse((mid(c)[0] - r, mid(c)[1] - r, mid(c)[0] + r, mid(c)[1] + r), outline=(0, 90, 255))
    trail = []
    for area, c in reversed(mp.trail):  # the path since arriving here, oldest light, newest dark
        if area != mp.area: break
        trail.append(c)
    trail = trail[:40][::-1]
    for i, (a, b) in enumerate(zip(trail, trail[1:])):
        if a in at and b in at: shade = int(220 - 200 * (i + 1) / max(1, len(trail) - 1)); draw.line((*mid(a), *mid(b)), fill=(255, shade, shade), width=3)
    for c, g in mp.shown.get("glyphs", {}).items():  # the marks the map names (+1, p2): the same names on the picture
        if c in at and len(g) > 1 and g[:1] != "@":
            draw.rectangle(draw.textbbox((at[c][0] + 16 * k - 20, at[c][1] + 1), g), fill="yellow"); draw.text((at[c][0] + 16 * k - 20, at[c][1] + 1), g, fill=(0, 0, 0))
    return img


def place_grid(mp, k=3):
    """The whole place seen so far (`Map.canvas`), enlarged `k` times and overlaid as `map_grid` does; grey cells were never seen. None before any cell of the area has a picture."""
    if mp.shown is None: mp.ascii()
    got = mp.canvas()
    if got is None: return None
    img, (x0, y0) = got
    cols, rows = img.width // 16, img.height // 16
    return overlay(img.resize((img.width * k, img.height * k)), mp, {(c * 16 * k, r * 16 * k): (x0 + c, y0 + r) for c in range(cols) for r in range(rows)}, k)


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
