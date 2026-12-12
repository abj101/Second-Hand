"""The state the actor reads each decision (`state`), the screen readers it is built from (menu rows, the cursor, the screen kind) and the checks an action's arguments must pass."""
import re
from dataclasses import dataclass

from bench.executor import DELTA
from player import history, know
from player.map import LABELLED, WALK
from player.senses import COLS, ROWS

KINDS = ("explore", "exit", "talk", "frontier", "thing", "place", "cell", "pick", "repeat", "type", "buttons", "press", "rim", "go", "step", "use")
ACTS = ("go", "step", "use")  # world actions that carry their own arguments (x, y / dir, n / dir): one fixed option each, never left off, keyed by area only
DEST = KINDS[1:6]  # the kinds that name a destination: one mechanism (act.travel) carries them out
SAID = 8  # the game's last texts the state quotes
STATE_CAP = 9000  # the state text, about 3,500 tokens: its map is never cut
COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}
CURSOR = "▶"  # the menu cursor glyph; the letter table is seeded with its hash (it is never learned from the teacher: Letters.learn skips cursors)


@dataclass
class Option:
    n: int; kind: str; text: str; target: object; source: str


@dataclass
class Dest:
    """Where an option goes. exit/talk: the edge (pos, dir) of `area`; thing/place: the cell `pos` (None: anywhere in `area`), facing `dir` there; frontier: untried edges on `bearing`."""
    kind: str; area: str; pos: tuple | None = None; dir: str | None = None; bearing: str | None = None; name: str = ""; handle: str = ""; lead: str = ""  # lead: the id of the lead this destination serves
    walk: bool = False  # a thing: walk into it (a door, stairs) instead of walking up to it and pressing A once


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
    battle = getattr(s, "battle", False)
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


def act_key(s, k, a):
    """Which go, step or use this is: the kind, the area and the cell it heads for (go: the map cell; step: where n steps lead; use: the cell faced), so the journal counts each target apart."""
    mp = s.map; p = tuple(mp.pos)
    if k == "go" and mp.shown and isinstance(a.get("x"), int) and isinstance(a.get("y"), int): x0, y0 = mp.shown["origin"]; at = (x0 + a["x"], y0 + a["y"])
    elif k in ("step", "use") and a.get("dir") in DELTA: n = a.get("n", 1) if k == "step" and isinstance(a.get("n"), int) else 1; at = (p[0] + DELTA[a["dir"]][0] * n, p[1] + DELTA[a["dir"]][1] * n)
    else: at = None
    return f"{k} {mp.area} {at}"


def args(s, option, data):
    """'' when a world action's arguments can run here, else why not (sent back to the decider once). Only what cannot run is refused: a cell off the map, bumped every time,
    or with no known way there, a bad direction or count. A wall believed only from its look is not refused: pressing tests it."""
    if option.kind not in ACTS: return ""
    d = data.get("dir")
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
        at = (x0 + x, y0 + y); shown["glyphs"].get(at)
        if at == tuple(s.map.pos): return f"you are already at ({x},{y})."
        if exit_at(shown, at): return ""  # a way-out letter: the walk goes through it
        if blocked(s, at): return "" if beside(s, at) else f"nothing beside ({x},{y}) is reachable yet."  # a wall, a person: the walk goes beside it (act.to)
        if s.map.route(at) is None: return f"no known way to ({x},{y}) yet: no floor you can reach touches it. Pick a cell next to floor, or step toward it."
    return ""


def _key(text): return "".join(c for c in text.upper() if c.isalpha())  # OCR noise ("DE? CANCEL" / "??DE? CANCEL") is one row


def okey(kind, t, s):
    """Which option this is, across decisions and whatever its text says: a destination by its place (a frontier by its bearing), a menu row by its position, explore and buttons by area."""
    if isinstance(t, Dest): return f"{kind} {t.area} {t.bearing or (t.pos, t.dir)}"
    if isinstance(t, dict) and "row" in t: return f"{kind} {s.view.layout} {t['row']},{t['col']}"
    if isinstance(t, dict): return f"{kind} {t.get('place') or s.map.area} {t.get('side') or ''}".rstrip()  # explore's lead: by the place and side it works on
    if isinstance(t, str): return f"{kind} {t}"  # a single button
    return f"{kind} {s.view.layout}" if kind in ("buttons", "leave", "type") else f"{kind} {s.map.area}"  # buttons keyed by layout, not by the keys pressed (they are chosen after the card is built)


def turned_lines(s):
    """One line per exit of this area whose presses turned the player back with a text (at most 2, the nearest first), last on the card."""
    mp = s.map
    es = sorted((e for e in mp.edges.values() if e.area == mp.area and mp.turned(e.area, e.pos, e.dir)), key=lambda e: _dist(e.pos, mp.pos))[:2]
    return [f'{COMPASS[e.dir]} exit: turned back ("{" ".join(e.back.split())[:70]}")' for e in es]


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
    lines = ['Places, how they connect and what is left to try in each (measured; {"do":"go","place":"aN"} walks there over these links; an edge is a side of a walkable cell never pressed, with ground beyond not seen yet):']
    for a in order:
        if a not in mp.areas or not mp.areas[a].cells and a != mp.area: continue
        tos = list(dict.fromkeys(e.to_area for e in mp.exits(a) if e.to_area != a))
        links = [f"-> {t} " + ("back, the way you first came in" if t == parent.get(a) else "forward") for t in tos]
        tags = [*(["you started here"] if a == order[0] else []), *(["you are here"] if a == mp.area else [])]
        lines.append(f"  {short(a)}{' [' + ', '.join(tags) + ']' if tags else ''}: " + ("; ".join(links) if links else "no way out found yet")
                     + ("; only known way out leads back" if links and all(t == parent.get(a) for t in tos) else "") + f". {left(mp, a)}")
    return lines


def working(s):
    """'Working on: exploring a4 north since decision 13; 12 edges left there.': the lead explore last worked on, until it has nothing untried left (then said once and dropped)."""
    lead = getattr(s, "lead", None)
    if not lead or lead["place"] not in s.map.areas: return []
    side, n = lead["side"], sum(len(us) for k, us in s.map.leads(lead["place"])["edges"].items() if lead["side"] in (None, k))
    what = f"exploring {lead['place']}" + (f" {side}" if side else "")
    if not n: s.lead = None; return [f"Finished: {what} has nothing untried left."]
    return [f"Working on: {what} since decision {lead['since']}; {n} edge{'s' * (n != 1)} left there."]


def left(mp, a):
    """'Left to try: north 12 edges (nearest 3 steps), east 2; 1 thing not checked; 5 steps away.' or 'Nothing untried left here.': measured from the map (Map.leads), any game."""
    got = mp.leads(a); parts = [f"{side} {len(us)} edge{'s' * (len(us) != 1)}" for side, us in sorted(got["edges"].items(), key=lambda kv: -len(kv[1]))]
    if got["things"]: parts.append(f"{len(got['things'])} thing{'s' * (len(got['things']) != 1)} not checked")
    if not parts: return "Nothing untried left here."
    far = "" if a == mp.area else f"; about {max(1, round(t[0]))} steps away" if (t := mp.trip(a)) else ""
    return "Left to try: " + ", ".join(parts) + far + "."


STILL = 3  # direction presses on an open screen that all bumped, none moved: a still screen (a title, a cut-scene, a picture), not a place


def walked(mp):
    """(moved, bumped): the direction presses in the current area that moved or cut, and that bumped. Measured; the state reads it, nothing is gated on it."""
    tallies = [e.tally for (a, _, d), e in mp.edges.items() if a == mp.area and d in DELTA]
    came = mp.came and mp.came.to_area == mp.area and mp.came.dir in DELTA  # walked in through a door or off an edge
    return sum(t["moved"] + t["cut"] for t in tallies) + bool(came), sum(t["blocked"] for t in tallies)


def next_to(mp):
    """The marks on the four cells touching the player, from the drawn map: measured, for any game. Facing one and pressing A is `use` that way."""
    g, (x, y), ways = mp.shown["glyphs"], mp.pos, mp.shown["exits"]
    near = [(m, d) for d, (dx, dy) in DELTA.items() if (m := g.get((x + dx, y + dy), "")) and m not in ".#?@"]
    say = lambda m, d: f"{m} {d} (a way out: step {d} to go through)" if m in ways or m[:1] == "<" else f"{m} {d} (use {d} faces it and presses A)"
    return "Next to you: " + ", ".join(say(m, d) for m, d in near) + "." if near else ""


def screen_line(s, k):
    """(line, map shown): what kind of screen this is and how such a screen works, from what was measured. Information for the actor, never a gate."""
    if k == "world":
        moved, bumped = walked(s.map) if s.map.area else (0, 0)
        if moved: return "Screen: a place seen from above that you walk in (direction presses have moved you here).", True
        if s.map._here().carried: return "Screen: a place seen from above that you walk in (the game walked you here; the screen scrolled with you).", True
        if bumped >= STILL:
            return (f"Screen: a still full screen. All {bumped} direction presses here moved nothing, so it is likely a title, a cut-scene or a picture, not a place to walk. "
                    "Buttons such as A or START usually move such a screen on."), False
        return "Screen: an open screen with no box. No direction press has moved you on it yet, so it is not yet known to be a place you walk in.", True
    if k == "picture": return "Screen: a full picture that a menu opened (not a place). B usually closes it.", False
    if k == "menu":
        on = next((t for _, _, t, cur in menu(s)[1] if cur), "")
        if keyboard(s) and not getattr(s, "battle", False):  # a grid is typed into, not chosen from: menu rules made the model pick rows (one letter each)
            return (f'Screen: a name-entry grid: a field to type a name into, not a list of choices. The cursor {CURSOR} is on the row "{on}". Each row holds letters; '
                    "the arrows move the cursor one letter, A types the letter under it, B deletes one, and the grid's END or OK cell finishes. "
                    '{"do":"type","text":<the name>} types a whole name and finishes it.'), False
        what = "a battle menu" if getattr(s, "battle", False) else "a name-entry grid" if keyboard(s) else "a menu"
        return (f'Screen: {what}. The cursor {CURSOR} is on "{on}". {{"do":"pick","row":"<row text>"}} moves the cursor to that row and chooses it, in one action. '
                "Or by hand: the arrows move the cursor and A chooses the row under it (whatever row that is). B goes back; SELECT does not choose a row."), False  # named, pick replaced A pressed on a misread cursor (12 of 12 offline)
    return "Screen: a text box.", False


def said_lines(texts, n=SAID, width=100):
    """The last `n` lines of game text, verbatim: a box that scrolls repeats its last row as the next box's first, so repeated rows are dropped and the rest packed into
    lines of up to `width` characters (as boxes, 'Wild POKéMON live' filled two of the 8 lines and the lab's line about the three balls fell out of the window)."""
    rows = []
    for t in texts[-3 * n:]:
        for r in t.split("\n"):
            r = " ".join(r.split())
            if r and (not rows or rows[-1] != r): rows.append(r)
    out = []
    for r in rows:
        if out and len(out[-1]) + 1 + len(r) <= width: out[-1] += " " + r
        else: out.append(r[:width])
    return out[-n:]


def state(s):
    """The text the actor reads with the screen: where, status, goal, what the game said, the screen (the map and its things on a world screen, the rows on a menu),
    the last actions, the plan of the last turn and the repeats the code can see."""
    k, _last = kind(s), s.texts[-1].replace("\n", " / ")[:120] if s.texts else None
    read = s.step - getattr(s, "text_at", s.step)
    world = k == "world" and s.map.area
    if world:  # the place by its name or its measured description, and how often the player has been in it
        n = sum(1 for _, a in s.map.visits if a == s.map.area)
        where = s.map.describe(s.map.area, s.map.pos) + (f", visited {n} time{'s' * (n != 1)}" if n else "")
        circ = s.map.circling()
        circle = [f"Going in circles: {circ[2]} visits between {s.map.describe(circ[0])} and {s.map.describe(circ[1])} with nothing new."] if circ else []
    else: where, circle = know.where(s), []
    journal = [l[:200] for l in s.journal.lines(8)] if s.journal.entries else []  # 8 lines of 200 characters (room for what the game did); the shrink below keeps 3
    recalled, s.recalled = s.recalled, []  # the hits of a recall action: shown once
    own = getattr(s, "own_goal", None)
    goal = [f"Your goal (you set it at decision {own[1]}): {own[0]}"] if own else [f"Goal: {s.goal[:150]}"]
    steer = getattr(s, "steer", None) or []
    goal = (["Your user's instructions (follow them; they come before your goal and plans):", *(f"  - {t[:200]}" + (f" (new: added at decision {n})" if (n := getattr(s, "steer_since", {}).get(t, 1)) > 1 and s.step - n < 5 else "") for t in steer[:10])] if steer else []) + goal
    said = said_lines(s.texts)  # the game's own words, verbatim: nobody else turns them into a goal
    plan_note = next((e["note"] for e in reversed(s.journal.entries) if e.get("note") and e["note"] != "continue"), "")
    repeats = [history.progress(s.journal.entries, s.step)] if s.step > 3 else []  # how much came of the last decisions, counted (was: "your last N actions gave nothing new")
    repeats += s.history.lines(s.journal.entries) if getattr(s, "history", None) else []
    skipped = skipped_run(s.journal.entries)
    if skipped: repeats.append(f"{skipped[0]} was skipped {skipped[2]} times: {skipped[1]}")
    line, mapped = screen_line(s, k)
    if world and mapped:
        room = [s.map.ascii(now=s.step), unexplored(s.map), *([o] if (o := outward(s.map)) else []), *places(s.map), *working(s)]
        ax, ay = s.map.shown["origin"]
        cells = {s.map._cell(c, r) for c in range(COLS) for r in range(ROWS)}  # the map numbers: cell minus origin
        def thing(t):  # the kind; a tracked sprite with none is an unnamed sprite
            mk = s.map.shown["glyphs"].get(tuple(t.pos), "").rstrip("?")
            track, at = t.id in s.map.tracked, f"at ({t.pos[0] - ax},{t.pos[1] - ay})" + (f" mark {mk}" if mk[:1].isalpha() or mk[:1] in "+!*" and len(mk) > 1 else "")
            guess = " (guess)" if t.source == "guess" and t.kind in LABELLED else ""
            moved = f", last moved {h}" if (h := s.map.heading.get(t.id) if track else None) else ""  # which way it walked last: the way it likely faces
            if track and t.kind is None: return f"unnamed sprite {at}{moved}"
            return f"{t.kind if t.kind in LABELLED else 'unknown'} {at}{guess}{moved}"
        things = [thing(t) for t in s.map.things() if tuple(t.pos) in cells and t.source != "rare" and not (t.source == "guess" and t.kind in LABELLED)]  # the eyes' guesses are not listed as things: they stay * marks  # tracks and labelled cells only: an odd-looking cell is a '*' on the map, a sprite named 'wall' is unknown
        room += ["Things on screen:", *things] if things else []
        room += [n] if (n := next_to(s.map)) else []
    elif k == "menu":
        entries = menu(s)[1]
        other = [t for r in rows(s) if re.search(r"[A-Za-z]", t := " ".join(r.replace("?", " ").split())) and not any(" ".join(e[2].replace("?", " ").split()) in t for e in entries)]
        room = [*(["Screen text:", *(f"  {t}" for t in other[:8])] if other else []), "Grid rows (letters, not choices):" if keyboard(s) else "Menu rows:", *(f'  "{text}"' + (" (cursor)" if cur else "") for _, _, text, cur in entries)]  # the title and the typed field: a name grid looks like any menu without them
    else: room = []

    def text(journal):
        head = [f"You are {getattr(s, 'name', '') or 'the player'}.", line, f"Where: {where}.", *circle, *([s.status] if s.status and (k != "menu" or getattr(s, "battle", False)) else []),
                *goal]
        head += [f"What the game said last (oldest first; the last {read} decisions ago):", *(f'  "{t}"' for t in said)] if said else []
        head += room + (["Last actions:", *journal] if journal else [])
        head += ["Recalled:", *recalled] if recalled else []
        head += [f"Your plan last turn: {plan_note[:150]}"] if plan_note else []
        head += repeats
        head += turned_lines(s)
        return "\n".join(head)

    out = text(journal)
    while len(out) > STATE_CAP:  # per section, not one global cut: the map is never cut; recent lines shrink to 3
        if len(journal) > 3: journal = journal[1:]
        else: break
        out = text(journal)
    return out


