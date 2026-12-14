"""The state the actor reads each decision (`state`), the screen readers it is built from (menu rows, the cursor, the screen kind) and the checks an action's arguments must pass."""
import re
from collections import Counter
from dataclasses import dataclass

from bench.executor import DELTA
from player import history, know
from player.map import LABELLED, SIDE, WALK
from player.menus import norm
from player.senses import COLS, ROWS

BATTLE = re.compile(r"\d+/ ?\d+|used |Wild |fainted|EXP\.|appeared!|Go! ")  # a fight's text (HP counts, moves, EXP, the wild one's name): not a fact about a place
HEARD = 3  # lines of what was heard in each place the Places list repeats
KINDS = ("explore", "exit", "talk", "frontier", "thing", "place", "cell", "pick", "repeat", "type", "buttons", "press", "rim", "go", "step", "use", "check")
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


def _groups(row):
    """[(start col, text)] of the entries in one row of glyph characters: words joined while at most one blank apart; box borders ('?' words) dropped."""
    words = [m for m in re.finditer(r"\S+", row) if set(m.group()) != {"?"}]
    groups = []
    for m in words:
        if groups and m.start() - groups[-1][2] <= 1: groups[-1][1] += " " + m.group(); groups[-1][2] = m.end()
        else: groups.append([m.start(), m.group(), m.end()])
    return [(g[0], g[1]) for g in groups]


def menu(s):
    """(Reading, entries): entries are (row, col, text, has_cursor) of the menu the cursor glyph sits in; [] when no row has one.
    The cursor row sets the entry columns (also where an unreadable 2 to 4 glyph word starts: PKMN beside FIGHT reads '??', and RUN stands under it); other rows within 2 glyph rows of each other count only where an entry starts at one of those columns.
    A trailing '?' is the box border, not the text. The party screen puts the cursor left of a row with no letters (its level): such an entry takes the word on the row above, its name."""
    reading = s.letters.read(s.view.glyphs)
    rows = [(r, "".join(s.letters.char(g) or "?" for g in row)) for r, row in enumerate(s.view.glyphs)]
    cursor = next(((r, t) for r, t in rows if CURSOR in t), None)
    if cursor is None: return reading, []
    at, text = cursor; plain = text.replace(CURSOR, " ")
    starts = sorted({c for c, _ in _groups(plain)} | {m.start() for m in re.finditer(r"(?<!\S)\?{2,4}(?!\S)", plain) if re.search("[A-Za-z]", plain)})
    chain = [at]
    for r, t in sorted(rows, key=lambda p: abs(p[0] - at)):  # rows joined to the cursor row by gaps of at most 2
        if r != at and (min(chain) - 2 <= r <= max(chain) + 2) and _groups(t): chain.append(r)
    found = []  # [row index, col, text, has_cursor, glyph row]
    for ri, (r, t) in enumerate(p for p in rows if p[0] in sorted(chain)):
        for c, name in _groups(t.replace(CURSOR, " ")):
            if c in starts: found.append([ri, starts.index(c), name.rstrip("?"), r == at and t.find(CURSOR) + 1 == c, r])
    mine = [e for e in found if e[4] == at]  # the entry the cursor is on, else the first on its row
    target = next((e for e in mine if e[3]), mine[0] if mine else None)
    if target: target[3] = True
    above = re.findall(r"[A-Z]{2,}", rows[at - 1][1]) if at else []
    if target and above and not any(ch.isalpha() for ch in target[2]): target[2] = above[0]
    return reading, [tuple(e[:4]) for e in found]


def kind(s):
    """'world', 'menu' (a choice is on screen), 'text' (a box with nothing to choose: carry_out advances it, the decider never sees it) or 'picture' (a full screen a menu pick opened: not a place)."""
    if s.view.layout == "open" and getattr(getattr(s, "map", None), "boxed", False): return "picture"
    if s.view.layout == "open" or s.layouts.get(s.view.layout) == "world": return "world"
    return "menu" if menu(s)[1] else "text"


def screen_kind(s):
    """'grid' for a name-entry grid (typed into, not chosen from; a battle menu is never one), else kind(s)."""
    return "grid" if kind(s) == "menu" and keyboard(s) and not getattr(s, "battle", False) else kind(s)


def menu_key(s):
    """The identity of the menu on screen: its layout and the norm texts of its rows, so another enemy name or a cursor move keeps it; None unless a menu is on screen."""
    if kind(s) != "menu": return None
    if screen_kind(s) == "grid": return f"{s.view.layout}|grid"
    return f"{s.view.layout}|" + "/".join(n for _, _, t, _ in menu(s)[1] if (n := norm(t)))


def entry(s, name):
    """{"row", "col", "text"} of the row on the menu on screen that is `name` (same text, upper case and stripped; else the same norm), or None."""
    want, key = name.strip().upper(), norm(name)
    for row, col, text, _ in menu(s)[1]:
        if text.strip().upper() == want or (key and norm(text) == key): return {"row": row, "col": col, "text": text}
    return None


def offer(s):
    """What the screen offers the decider (decide.schema enums and the prompt's lines): the screen kind; the menu rows it can pick (on a menu: the rows on screen, then those learned
    for this menu); the places the Places list names (on a mapped world screen); the marks of the map (walk_to's names). Nothing fails on a screen with no map."""
    k, mp = screen_kind(s), getattr(s, "map", None)
    rows = []
    if k == "menu":
        rows = [t for _, _, t, _ in menu(s)[1]] + (list(s.menus.reach(menu_key(s))) if getattr(s, "menus", None) else [])
    places = []
    if k == "world" and mp and mp.area and screen_line(s, "world")[1]:
        places = [a for a in listed(mp) if not (a == mp.area and left(mp, a) == "Nothing untried left here.")]
        for a in {a for a, _ in mp.signs}:  # the names signs gave its parts and the places they lead to, when something is left to try there
            edges = mp.untried(a, start=mp.last_pos(a)); places += [n for n in (*mp.named(a), *(x for x, (at, *_) in mp.unfound().items() if at == a)) if mp.pool(a, n, edges=edges)]
    marks = list(((mp.shown if mp else None) or {}).get("marks") or {})
    return {"screen": k, "rows": list(dict.fromkeys(rows)), "places": places, "marks": marks}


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


def listed(mp):
    """The place ids the Places list names, first visit first: those with cells, and the one the player is in."""
    return [a for a in dict.fromkeys(a for _, a in mp.visits) if a in mp.areas and (mp.areas[a].cells or a == mp.area)]


def heard(mp, said, area, name=None, cap=HEARD):
    """What the game said in `area` (in its part `name`, when signs split it), first heard first, battles left out: what was found out there, so a place passed through is not new."""
    out = []
    for r in said:
        if r.get("area") != area or BATTLE.search(r["text"]) or name and mp.region(area, r.get("faced_cell") or r.get("pos")) != name: continue
        t = " ".join(r["text"].split())[:80]
        if t not in out: out.append(t)
    return [f'      heard: "{t}"' for t in out[:cap]]


def spent(mp, place):
    n = mp.spent.get(place, 0)
    return f"{n} decision{'s' * (n != 1)} spent here" if n else "no decision made here yet"


def places(mp, said=()):
    """'Places (measured ...)': every place visited, first visit first, with its ways out and where each led, a link marked back when it is the way the place was first
    entered (toward where you started), forward otherwise. The graph Map.trip walks for explore with a place."""
    if not mp.visits: return []
    order = list(dict.fromkeys(a for _, a in mp.visits))
    parent, prev = {}, None
    for _, a in mp.visits:
        if a not in parent: parent[a] = prev
        prev = a
    short = lambda a: f'{a} "{", ".join(mp.named(a)) or mp.areas[a].label or (mp.areas[a].caption or "")[:30] or "no name"}"' + (f" ({mp.areas[a].kind})" if mp.areas[a].kind in ("indoors", "outdoors") else "")
    lines = ['Places, how they connect, what you heard and found in each and what is left to try (measured; {"do":"explore","place":"aN"} or a place name in quotes goes there and explores it; an edge is a side of a walkable cell never pressed, with ground beyond not seen yet):']
    for a in listed(mp):
        tos = list(dict.fromkeys(e.to_area for e in mp.exits(a) if e.to_area != a))
        links = [f"-> {t} " + ("back, the way you first came in" if t == parent.get(a) else "forward") for t in tos]
        tags = [*(["you started here"] if a == order[0] else []), *(["you are here"] if a == mp.area else [])]
        lines.append(f"  {short(a)}{' [' + ', '.join(tags) + ']' if tags else ''}: " + ("; ".join(links) if links else "no way out found yet")
                     + ("; only known way out leads back" if links and all(t == parent.get(a) for t in tos) else "") + f". {left(mp, a)}" + (f" {spent(mp, a)}." if len(mp.named(a)) < 2 else ""))
        lines += signposts(mp, a, said) if len(mp.named(a)) > 1 else [*signposts(mp, a, said), *heard(mp, said, a)]
    return lines


def signposts(mp, a, said=()):
    """One line for each name the signs of place `a` gave: where its sign stands, what it says and what is left to try in its part; then the places those signs lead to that were not found yet. Any of
    these names can be explored as a place."""
    out, names, count = [], mp.named(a), lambda n: f"{n} edge{'s' * (n != 1)} left to try"
    if not names: return []
    here, edges = mp.region(a, mp.pos) if a == mp.area else None, mp.untried(a, start=mp.last_pos(a)) if len(names) > 1 else []
    for name, cell in names.items():
        x, y = cell[0] - mp.pos[0], cell[1] - mp.pos[1]
        away = " and ".join(f"{abs(v)} {w}" for v, w in ((y, "south" if y > 0 else "north"), (x, "east" if x > 0 else "west")) if v)
        text = " ".join(next(s["text"] for (at, _), s in mp.signs.items() if at == a and s["name"] == name).split())[:90]
        out.append(f'    "{name}"{" [you are in this part]" if name == here else ""}: its sign' + (f" ({away} of you)" if a == mp.area else "") + f' says "{text}"'
                   + (f"; {count(len(mp.pool(a, name, edges=edges)))} in this part; {spent(mp, name)}" + _part(mp, a, name) if len(names) > 1 else "; how far it reaches is not known until a sign with another name is read"))
        if len(names) > 1: out += heard(mp, said, a, name)
    for name, (at, road, known, side) in mp.unfound().items():
        if at == a: out.append(f'    "{name}": not found yet. The sign of {road} names it' + (f"; {known} is the other way, so it likely lies {side} of that sign" if side else "") + f'. {{"do":"explore","place":"{name}"}} heads for it.')
    return out


def _part(mp, a, name):
    """'; written on the map: MART; 2 doors not gone through' for the part `name` of `a`."""
    inside = lambda c: mp.region(a, c) == name
    words = sorted({l for c, l, _ in mp.labelled(a) if inside(c)}); doors = [c for _, c in mp.unentered(a) if inside(c)] if a == mp.area else []
    return (f"; written on the map: {', '.join(words)}" if words else "") + (f"; {len(doors)} door{'s' * (len(doors) != 1)} not gone through" if doors else "")


def ways(mp, first=()):
    """'Ways on from here:', one action a line: places signs name that were not found yet, the sides of this place with untried edges, the other places that have some. Last in the state: the model picks from the
    list it reads last. On 49 logged moments where moving on was right it did 9 times with the things to check there, 46 with this (52 others, not used for choosing: 7 and 51)."""
    count = lambda n: f"{n} untried edge{'s' * (n != 1)}"
    doors, marks = mp.unentered() if mp.area else [], _marks(mp)
    out = list(first) + ([f"explore: goes through the nearest door not gone through{(' (' + m + ')') if (m := marks.get(doors[0][1])) else ''}, then untried edges."] if doors else [])  # `first`: the open errands' ways (Intents.ways)
    out += [f"explore {name}: a place you have not been to. The sign of {road} names it" + (f"; {known} is the other way, so it likely lies {side} of that sign." if side else ".") for name, (at, road, known, side) in mp.unfound().items() if at == mp.area]
    out += [f"explore {side}: {count(len(us))} ahead" for side, us in sorted(mp.leads(mp.area)["edges"].items(), key=lambda kv: -len(kv[1]))]
    out += [f"explore {a}: {count(n)} there" for a in listed(mp) if a != mp.area and (n := sum(map(len, mp.leads(a)["edges"].values()))) and mp.trip(a)]
    return ["Ways on from here:", *("  " + w for w in out)] if out else []


STUCK = 3  # decisions in a row on menus with nothing new before the state says how to leave


def leave(s):
    """Said last on a menu, outside a fight, after STUCK decisions on menus that gave nothing new: how long, and that back leaves it. 21 logged decisions inside a computer's menus: left on 7 of them without it, on 18 with it.
    Never in a fight: there the same line made the model go back instead of attacking (22 of 46)."""
    n = 0
    for e in reversed(s.journal.entries):
        if not e.get("option", "").startswith(("pick ", "scroll", "back")) or e.get("new"): break
        n += 1
    return [f'You have been in these menus for {n} decisions with nothing new. {{"do":"back"}} leaves this menu.'] if n >= STUCK and not getattr(s, "battle", False) else []


def working(s):
    """'Working on: exploring a4 north since decision 13; 12 edges left there.': the lead explore last worked on, until it has nothing untried left (then said once and dropped)."""
    lead = getattr(s, "lead", None)
    if not lead or lead["place"] not in s.map.areas: return []
    side = lead["side"]; n = sum(side in (None, SIDE[u[2]]) for u in s.map.pool(lead["place"], lead.get("name"), start=s.map.last_pos(lead["place"])))
    what = f"exploring {lead.get('name') or lead['place']}" + (f" {side}" if side else "")
    if not n: s.lead = None; return [f"Finished: {what} has nothing untried left."]
    return [f"Working on: {what} since decision {lead['since']}; {n} edge{'s' * (n != 1)} left there."]


def left(mp, a):
    """'Left to try: north 12 edges (nearest 3 steps), east 2; 1 thing not checked; 5 steps away.' or 'Nothing untried left here.': measured from the map (Map.leads), any game."""
    got = mp.leads(a); parts = [f"{side} {len(us)} edge{'s' * (len(us) != 1)}" for side, us in sorted(got["edges"].items(), key=lambda kv: -len(kv[1]))]
    if got["things"]: parts.append(f"{len(got['things'])} thing{'s' * (len(got['things']) != 1)} to check")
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
    say = lambda m, d: f"{m} {d} (a way out: walk_to {m} to go through)" if m in ways or m[:1] == "<" else f"{m} {d} (use {d})"
    return "Next to you: " + ", ".join(say(m, d) for m, d in near) + "." if near else ""


def _marks(mp):
    """{cell: mark} of the drawn map (Map.ascii's marks, reversed): what walk_to names."""
    return {tuple(c): m for m, c in ((mp.shown or {}).get("marks") or {}).items()}


def _beside(a, b):
    """Two cells touch: one of the eight around the other, or up to two cells apart along a row."""
    dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
    return dx <= 1 and dy <= 1 or dy == 0 and dx <= 2


def written_lines(mp, cap=4):
    """'Written on the map here' (Map.labelled) and 'Doors not gone through here' (Map.unentered), each item with its mark on the drawn map, nearest first, up to `cap`
    each. A door beside a written name says which. Only what has a mark on the drawn map is listed: the marks are what walk_to takes."""
    marks, reach = _marks(mp), mp.reach(mp.area) if mp.area else {}
    names = [(c, lab, marks[c], round(n)) for c, lab, _ in mp.labelled() if c in marks and (n := mp.steps_to(reach, c)) is not None][:cap]
    out = []
    if names: out.append("Written on the map here: " + ", ".join(f"{lab} ({m}, {n} step{'s' * (n != 1)} away)" for _, lab, m, n in names) + ".")
    doors = [(c, round(n)) for n, c in mp.unentered() if c in marks][:cap]
    if doors:
        item = lambda c, n: f"{marks[c]} ({n} step{'s' * (n != 1)} away" + next((f", beside {m} {lab}" for x, lab, m, _ in names if _beside(x, c)), "") + ")"
        out.append("Doors not gone through here: " + ", ".join(item(c, n) for c, n in doors) + ". walk_to the mark to go in.")
    return out


def to_check(mp, cap=8):  # 4 hid Oak behind the aides re-checked again and again (vb21_1)
    """The things of the drawn map nobody pressed A at, best first, one line a look (Map.to_try): what one like it did before, else what it looks like."""
    marks, rows, more = {tuple(c): m for m, c in mp.shown["marks"].items()}, {}, Counter()
    for _, steps, at, look, who in mp.to_try():
        if at not in marks: continue
        key = who or look; more[key] += key in rows
        kind = "a person" if mp.track_kind.get(who, (None,))[0] == "person" else "standing apart from the ground"
        said = mp.known.words(look); said = said if who is None or "showed a text" in said else kind if "not known" in said or kind == "a person" else said
        led, shut = mp.walked_into(look) if who is None and not mp.known.rows.get(look, {}).get("text") and mp.known.rows.get(look, {}).get("kind") in ("door or entrance", None, "", "other") else (0, 0)  # where walking is the test: a door, or not known, and A showed nothing yet
        said += f"; walking into one like it: {f'led somewhere {led}x' if led else ''}{', ' if led and shut else ''}{f'bumped {shut}x' if shut else ''}" if led or shut else ""  # measured, beside the guess
        rows.setdefault(key, f"  {marks[at]} {(n := round(steps))} step{'s' * (n != 1)} away: {said}" + (f", last moved {h}" if (h := mp.heading.get(who)) else ""))
    return ["Not found out yet here (exploring checks what it comes by; check with the mark goes to one on purpose; 'looks like' is only a guess until a check or a walk shows it):",
            *(r + (f"; {more[k]} more alike" if more[k] else "") for k, r in list(rows.items())[:cap])] if rows else []


def screen_line(s, k):
    """(line, map shown): what kind of screen this is and how such a screen works, from what was measured. Information for the actor, never a gate."""
    if k == "world":
        moved, bumped = walked(s.map) if s.map.area else (0, 0)
        if moved: return "Screen: a place seen from above that you walk in (direction presses have moved you here).", True
        if s.map._here().carried: return "Screen: a place seen from above that you walk in (the game walked you here; the screen scrolled with you).", True
        if bumped >= STILL:
            return (f"Screen: a still full screen. All {bumped} direction presses here moved nothing, so it is likely a title, a cut-scene or a picture, not a place to walk. "
                    "confirm or open_menu usually moves such a screen on."), False
        return "Screen: an open screen with no box. No direction press has moved you on it yet, so it is not yet known to be a place you walk in.", True
    if k == "picture": return "Screen: a full picture that a menu opened (not a place). back usually closes it.", False
    if k == "menu":
        on = next((t for _, _, t, cur in menu(s)[1] if cur), "")
        if keyboard(s) and not getattr(s, "battle", False):  # a grid is typed into, not chosen from: menu rules made the model pick rows (one letter each)
            return (f'Screen: a name-entry grid: a field to type a name into, not a list of choices. The cursor {CURSOR} is on the row "{on}". '
                    '{"do":"type","text":<the name>} types a whole name and finishes it.'), False
        what = "a battle menu" if getattr(s, "battle", False) else "a name-entry grid" if keyboard(s) else "a menu"
        return f'Screen: {what}. The cursor {CURSOR} is on "{on}". {{"do":"pick","row":"<row text>"}} moves the cursor to that row and chooses it, in one action.', False  # named, pick replaced A pressed on a misread cursor (12 of 12 offline)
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
    journal = [l[:200] for l in s.journal.lines(4 if world else 8)] if s.journal.entries else []  # 200 characters a line (room for what the game did); the shrink below keeps 3
    own = getattr(s, "own_goal", None)
    goal = [f"Your goal (you set it at decision {own[1]}): {own[0]}"] if own else [f"Goal: {s.goal[:150]}"]
    if getattr(s, "intents", None) and (reminders := s.intents.lines(s)): goal = reminders  # the reminders the player set for itself stand in for the goal line (player/intents.py); the user's steering lines stay above
    steer = getattr(s, "steer", None) or []
    goal = (["Your user's instructions (follow them; they come before your goal and plans):", *(f"  - {t[:200]}" + (f" (new: added at decision {n})" if (n := getattr(s, "steer_since", {}).get(t, 1)) > 1 and s.step - n < 5 else "") for t in steer[:10])] if steer else []) + goal
    said = said_lines(s.texts)  # the game's own words, verbatim: nobody else turns them into a goal
    plan_note = next((e["note"] for e in reversed(s.journal.entries) if e.get("note") and e["note"] != "continue"), "")
    repeats = [history.progress(s.journal.entries, s.step)] if s.step > 3 else []  # how much came of the last decisions, counted (was: "your last N actions gave nothing new")
    repeats += s.history.lines(s.journal.entries) if getattr(s, "history", None) else []
    skipped = skipped_run(s.journal.entries)
    if skipped: repeats.append(f"{skipped[0]} was skipped {skipped[2]} times: {skipped[1]}")
    line, mapped = screen_line(s, k); last = []
    if world and mapped:
        room = [s.map.ascii(now=s.step), *written_lines(s.map)]; untried, on = to_check(s.map), ways(s.map, s.intents.ways(s) if hasattr(getattr(s, "intents", None), "ways") else ()); room += [*(untried if on else []), *places(s.map, getattr(s, "said", ())), *working(s)]
        ax, ay = s.map.shown["origin"]
        cells = {s.map._cell(c, r) for c in range(COLS) for r in range(ROWS)}  # the map numbers: cell minus origin
        def thing(t):  # the kind; a tracked sprite with none is an unnamed sprite
            mk = s.map.shown["glyphs"].get(tuple(t.pos), "").rstrip("?")
            track, at = t.id in s.map.tracked, f"at ({t.pos[0] - ax},{t.pos[1] - ay})" + (f" mark {mk}" if mk[:1].isalpha() or mk[:1] in "+!*" and len(mk) > 1 else "")
            guess = " (guess)" if t.source == "guess" and t.kind in LABELLED else ""
            moved = f", last moved {h}" if (h := s.map.heading.get(t.id) if track else None) else ""  # which way it walked last: the way it likely faces
            if track and t.kind is None: return f"unnamed sprite {at}{moved}"
            return f"{t.kind if t.kind in LABELLED else 'unknown'} {at}{guess}{moved}"
        listed = {tuple(t[2]) for t in s.map.to_try()}
        things = [thing(t) for t in s.map.things() if tuple(t.pos) in cells and tuple(t.pos) not in listed and t.source != "rare" and not (t.source == "guess" and t.kind in LABELLED)]  # the eyes' guesses are not listed as things: they stay * marks  # tracks and labelled cells only: an odd-looking cell is a '*' on the map, a sprite named 'wall' is unknown
        room += ["Also on screen:" if untried else "Things on screen:", *things] if things else []
        room += [n] if (n := next_to(s.map)) else []
        last = on or untried  # nowhere left to go: what can still be checked
    elif k == "menu":
        entries = menu(s)[1]
        last = leave(s)
        other = [t for r in rows(s) if re.search(r"[A-Za-z]", t := " ".join(r.replace("?", " ").split())) and not any(" ".join(e[2].replace("?", " ").split()) in t for e in entries)]
        room = [*(["Screen text:", *(f"  {t}" for t in other[:8])] if other else []), "Grid rows (letters, not choices):" if keyboard(s) else "Menu rows:", *(f'  "{text}"' + (" (cursor)" if cur else "") for _, _, text, cur in entries)]  # the title and the typed field: a name grid looks like any menu without them
    else: room = []

    def text(journal):
        head = [f"You are {getattr(s, 'name', '') or 'the player'}.", line, f"Where: {where}.", *circle, *([s.status] if s.status and (k != "menu" or getattr(s, "battle", False)) else []),
                *goal]
        head += [f"What the game said last (oldest first; the last {read} decisions ago):", *(f'  "{t}"' for t in said)] if said else []
        head += room + (["Last actions:", *journal] if journal else [])
        head += [f"Your plan last turn: {plan_note[:150]}"] if plan_note and not world and not s.journal.dead() else []  # on a menu only: while walking it was repeated (54 of 55 with the line after a decision that gave nothing, 13 without)
        head += repeats
        head += turned_lines(s) + last
        return "\n".join(head)

    out = text(journal)
    while len(out) > STATE_CAP:  # per section, not one global cut: the map is never cut; recent lines shrink to 3
        if len(journal) > 3: journal = journal[1:]
        else: break
        out = text(journal)
    return out


