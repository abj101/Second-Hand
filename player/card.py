"""The situation card and its options: only measured and game facts become options; at most 3 guesses, worded as guesses; `buttons` last."""
import re
from types import SimpleNamespace
from dataclasses import dataclass

from bench.executor import DELTA

KINDS = ("walk", "explore", "exit", "talk", "pick", "buttons", "guess")
MAX_OPTIONS, MAX_GUESSES, CARD_CAP = 9, 3, 1500
COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}
CURSOR = "▶"  # the menu cursor glyph; the letter table is seeded with its hash (it is never learned from the teacher: Letters.learn skips cursors)
TALKABLE, GUESSABLE = ("person", "object", "sign"), ("door", "stairs", "person", "object", "sign")


@dataclass
class Option:
    n: int; kind: str; text: str; target: object; source: str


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


def _dist(a, b): return abs(a[0] - b[0]) + abs(a[1] - b[1])


def targets(s):
    """Cells worth walking to, nearest first: Map's frontier plus seen cells beside a walked one whose look has never been tried, or has been seen to cut to another area."""
    mp = s.map; a = mp.areas[mp.area]
    tried = {}
    def known(look):
        if look not in tried: tried[look] = any((e := s.looks.expect(look, d)) and e[0] != "cut" for d in DELTA)  # a look that other runs saw lead to a cut (a door, stairs) is still worth a try
        return tried[look]
    near = [at for at in a.cells if at not in a.walked and not known(a.cells[at]) and any((at[0] + dx, at[1] + dy) in a.walked and (at[0] + dx, at[1] + dy, d) not in a.blocked
            for d, (dx, dy) in ((d, (-v[0], -v[1])) for d, v in DELTA.items()))]
    cuts = [at for at, look in a.cells.items() if at not in a.walked and any((e := s.looks.expect(look, d)) and e[0] == "cut" for d in DELTA)]  # looks other runs saw cut to another area
    here = mp.pos
    return sorted({*mp.frontier(), *near, *cuts}, key=lambda c: (_dist(c, here), c))


def _guessed(s):
    """Cells whose look the teacher guessed to be a door, stairs, person, object or sign and nothing has tested yet. Read from the guess rows themselves:
    a migrated measured 'wall' (a person bumped into) outranks the guess in LookTable.label, but the guess is what tells a person from a wall."""
    mp = s.map; a = mp.areas[mp.area]; out = []
    for at, look in a.cells.items():
        if at == tuple(mp.pos) or at in a.walked or (mp.area, at) in s.tried: continue
        g = next((r for r in reversed(s.looks.kinds.get(look, [])) if r.get("source") == "guess"), None)
        kind = g["label"].removeprefix("kind:") if g else None
        if kind in GUESSABLE and not (kind in ("door", "stairs") and any((e := s.looks.expect(look, d)) and e[0] == "moved" for d in DELTA)):
            out.append(SimpleNamespace(pos=at, kind=kind))
    return out


def _world(s):
    mp, measured, guesses = s.map, [], []
    here, walked = mp.pos, mp.areas[mp.area].walked if mp.area else set()
    by = {}
    for f in targets(s):
        dx, dy = f[0] - here[0], f[1] - here[1]
        if (dx, dy) != (0, 0): by.setdefault(("RIGHT" if dx > 0 else "LEFT") if abs(dx) >= abs(dy) else ("DOWN" if dy > 0 else "UP"), []).append(f)
    found = []
    for d, cells in by.items():  # the nearest edge cell the route search can reach, per direction
        near = next((c for c in cells[:6] if mp.route(c) is not None), None)
        if near: found.append((_dist(near, here), d, near, len(cells)))
    for dist, d, near, n in sorted(found)[:3]:
        measured.append(("explore", f"explore {COMPASS[d]}: the nearest unexplored edge is {dist} steps away ({n} edge cells that way)", near, "measured"))
    exits = {(e.pos, e.dir): e for e in mp.exits(mp.area) if e.dir in COMPASS}  # a cut after A (a battle, a scripted warp) is not an exit one can walk through
    for e in sorted(exits.values(), key=lambda e: _dist(e.pos, here))[:2]:
        to = mp.region(e.to_area, e.to_pos) or e.to_area
        measured.append(("exit", f"take the exit {COMPASS[e.dir]} at {_dist(e.pos, here)} steps away, to {to}", e, e.source))
    things = [t for t in mp.things() if t.pos != here]
    for t in sorted((t for t in things if t.source != "guess" and t.kind in TALKABLE), key=lambda t: _dist(t.pos, here))[:2]:
        measured.append(("talk", f"talk to the {t.kind} {_dist(t.pos, here)} steps away", t, t.source))
    if mp.area:
        names, region = mp.areas[mp.area].names, mp.region()
        back = min(((at, name) for at, name in names.items() if name != region), key=lambda p: _dist(p[0], here), default=None)
        if back: measured.append(("walk", f"walk back to {back[1]}", back[0], "measured"))
    for t in sorted(_guessed(s), key=lambda t: _dist(t.pos, here))[:MAX_GUESSES]:
        guesses.append(("guess", f"possible {t.kind} (a guess from its look, untested), {_dist(t.pos, here)} steps away", t, "guess"))
    return measured, guesses


def options(s):
    buttons = ("buttons", 'press buttons (only if you list "keys" to press, for example ["UP", "A"])', None, "measured")
    k, picks = kind(s), []
    if k == "menu":
        _, entries = menu(s)
        picks = [("pick", f'pick "{name}"', {"row": ri, "col": ci, "text": name}, "game") for ri, ci, name, _ in entries]
        measured, guesses = picks, []
    elif k == "world" and s.map.area: measured, guesses = _world(s)
    else: measured, guesses = [], []
    idle = [e for e in s.journal.entries[-2:] if e["option"].startswith("press buttons") and e.get("effects") == ["no_change"]]
    if len(idle) == 2 and (measured or s.view.layout == "open" and guesses): buttons = None  # two button presses in a row changed nothing: offer something else (the decider's fallback moves nothing)
    measured = measured[:MAX_OPTIONS - 1]
    guesses = guesses[:min(MAX_GUESSES, MAX_OPTIONS - 1 - len(measured))]
    return [Option(n, *o) for n, o in enumerate([*measured, *guesses, *([buttons] if buttons else [])], 1)]


def card(s, options):
    where = (s.map.area and s.map.region()) or s.map.area or "unknown place"
    last = s.texts[-1].replace("\n", " / ")[:200] if s.texts else None
    tail = ["Options:", *(f"{o.n}. {o.text[:110]}" for o in options)]
    journal = [l[:170] for l in s.journal.lines(6)]
    objs = [f"- {o['text'][:100]} (game text: \"{o['quote'][:60]}\")" for o in getattr(s, "objectives", [])[:3]]
    lessons = [f"- {'(from earlier play; may be wrong) ' if l['earlier'] else ''}{l['text'][:120]}" for l in getattr(s, "lessons", [])[:3]]
    while True:
        head = [f"Where: {where}, position {tuple(s.map.pos)}.", f"Goal: {s.goal[:150]}"]
        if objs: head += ["Open objectives:", *objs]
        if lessons: head += ["Lessons:", *lessons]
        if journal: head += ["Last decisions:", *journal]
        if last: head.append(f'Last text read: "{last}"')
        text = "\n".join([*head, *tail])
        if len(text) <= CARD_CAP or not (journal or lessons or objs): return text[:CARD_CAP]
        if journal: journal = journal[1:]  # the card stays under the cap by dropping the oldest journal line first, then lessons, then objectives
        elif lessons: lessons = lessons[1:]
        else: objs = objs[1:]
