"""Carrying out one chosen option. Reflexes, and only these: run the intention, advance a text box that offers no choice, stop on a wake."""
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from PIL import ImageChops

from agent.observer import wait_settled
from bench.executor import DELTA
from player.card import DEST, _key, cursor_at, exit_at, keyboard, kind, menu, okey, rows, typed
from player import card
from player.decide import CONTROL, OFFER
from player.map import SIDE
from player.senses import COLS, PLAYER, ROWS, outcome
from player.things import KINDS
from player.watch import LOW, health

# calibration knobs, tuned on the bench: unknown looks that wake, presses without a new cell, texts remembered, text presses, walk presses.
UNKNOWN, NO_PROGRESS, SEEN_TEXTS, ADVANCE, WALK, BATCH = 6, 8, 20, 30, 30, 100  # BATCH: untried edges one explore pressed at most (fixm_s1: a room held 84 untried edges, the old cap of 20 ended every sweep before the cut-predicted stairs, which go last)
DOORS = 3  # doors explore tries in one decision before it goes on to edges: a shut one costs one bump
ROAM = 4  # cells around where exploring talked to somebody in which it talks to nobody else: one who turns or walks off and back looks like another (one man was asked 5 times)
CHASE = 5  # tries to face a walking sprite and press A before it walks on
TYPED = 3  # A presses on a text-entry screen when no text is given
NAME_MAX, GRID_PRESSES = 10, 40  # letters typed at most; arrow presses to reach one letter
NOTHING = 3  # move presses in a row that change no pixel end the walk (fix-s 4: a frontier walk pressed DOWN 24 times on a dead screen)
SAME = 8  # cells of the 81-cell screen that may differ and the screen still be the same place: the sprites that moved; one cell of scroll moves 9 ground cells
LEGS, FRONT_IDLE, SEEN = 6, 3, ("door", "stairs", "person", "sign")  # a trip: exits crossed at most, edges in a row on a bearing that bring no new cell, the kinds that are worth stopping for when first seen
ROUNDS, NO_EFFECT, FIGHT = 20, 2, "FIGHT"  # a repeat: rounds at most, rounds in a row without an enemy drop that end it, the main battle menu's entry that opens the moves (Pokemon Red's)


@dataclass
class Wake:
    kind: str; effects: list = field(default_factory=list); presses: list = field(default_factory=list); detail: str = ""; typed: str = ""  # typed: 'text field changed: now "AB"' when a small part of a screen changed (a typed letter)
    where: str = ""  # the journal's words for where the action left the player (see _where)
    game: str = ""  # what the game did during the action, in order (said a text, said it again, moved the player, opened a menu): shown on the result line


def _short(mp, area):
    """The area's name, else 'a2': Map.describe without its list of ways out."""
    return re.sub(r", .*\)$", ")", mp.describe(area, mp.pos if area == mp.area else None))  # the part of the area the player stands in, when signs split it


def _where(s, area, mpos, keys, status=""):
    """Where the action left the player, measured: through an exit into another area (its letter on the last ascii, else the way pressed), a walk that ended beside its
    target, a bump into a wall, or the cell it stands on in this area's numbers."""
    mp = s.map
    if mp.area != area:
        via = next((l for l, e in (mp.shown or {}).get("exits", {}).items() if e.area == area and e.to_area == mp.area), None)
        through = f"through {via}" if via else f"{keys[-1].lower()} through an exit" if keys and keys[-1] in DELTA else "through an exit"
        back = any(a == mp.area for _, a in mp.visits[:-1])
        return f"went {through} {'back to' if back else 'to'} {_short(mp, mp.area)}" + ("" if back else ", new place")
    a = mp.anchor.get(mp.area)
    if not a: return ""
    if status == "beside": return f"stopped next to {mp.at()} in {_short(mp, mp.area)}, not on it, facing {mp.facing}"
    if tuple(mp.pos) == tuple(mpos) and keys and keys[-1] in DELTA:
        wall = (mp.pos[0] + DELTA[keys[-1]][0] - a[0], mp.pos[1] + DELTA[keys[-1]][1] - a[1])
        return f"bumped a wall at ({wall[0]},{wall[1]})"
    return f"now at {mp.at()} in {_short(mp, mp.area)}"


def here(s):
    """The journal's words for where the player stands, for an action that moved nothing (a skipped one): on a menu, the cursor's row."""
    if kind(s) == "menu": return _cursor_words(s, None)
    return f"now at {s.map.at()} in {_short(s.map, s.map.area)}" if s.map.at() and kind(s) == "world" else ""


def _menu_now(s):
    """(row texts, the cursor's row text) of the menu on screen, or ([], '')."""
    entries = menu(s)[1] if kind(s) == "menu" else []
    return [e[2] for e in entries], next((e[2] for e in entries if e[3]), "")


def _cursor_words(s, before):
    """What an action did to a menu, measured: the menu it left on screen, the cursor's move, or where the cursor stays. `before`: (rows, cursor row) at the start, or None.
    A press on a menu moves a cursor, never the player: walls and map cells are not its words."""
    rows_, on = _menu_now(s)
    if not rows_: return ""
    if before is None or before[0] != rows_: return "the menu now shows " + " / ".join(f'"{r}"' for r in rows_[:6]) + (f', cursor on "{on}"' if on else "")
    return f'cursor moved from "{before[1]}" to "{on}"' if on != before[1] else f'cursor still on "{on}"'


def _screen(s):
    """(kind, menu key, the cursor's row text, glyph rows, cursor cell) of the screen now: what one press is classified by. The menu key (card.menu_key) names the menu by its
    rows and not its cursor, so moving the cursor is not a new menu."""
    k = kind(s)
    if k == "world": return k, None, None, None, None
    shown = rows(s)
    return k, card.menu_key(s), next((e[2] for e in menu(s)[1] if e[3]), None) if k == "menu" else None, shown, cursor_at(s)


def _effect(s, key, out, before, after):
    """What one press did, measured from the screen before and after it: a world press by where it moved, a menu press by what it opened, typed or moved, a text box by
    whether its text changed."""
    (kb, mb, _, rb, cb), (ka, ma, _, ra, ca) = before, after
    if ka != kb: return "closed" if kb == "menu" and key == "B" and ka in ("world", "text") else "showed a text" if ka == "text" else "changed screen"
    if kb == "world": return {"moved": "moved", "blocked": "bumped", "cut": "changed place"}.get(out, "nothing")
    if kb == "menu":
        if keyboard(s) and typed(rb, ra): return "typed"  # a grid's key is the same on every letter: its typed letter is told by the rows, first
        if ma != mb: return "changed screen" if key == "B" else "opened"
        return "moved the cursor" if ca != cb else "nothing"
    return "showed a text" if rb != ra else "nothing"


SPEAKER = re.compile(r"^([A-Z][A-Z .]{1,18}?):\s")  # a leading NAME: in capitals: the speaker, not a game word
THENS = ("a choice opened", "put back where you started", "the screen changed to a new place", "nothing changed", "moved on")


def clean(text):
    """A text without its box frame: per line the leading and trailing '?' (frame glyphs the letter table cannot read) and spaces stripped, empty lines dropped. # a real '?' at a line end is lost; fix in the reader if it matters."""
    return "\n".join(l for l in (l.strip(" ?") for l in str(text).split("\n")) if l)


def _extends(last, first):
    """`last` with `first` merged into it when the page caught the same line mid-way (a tail of one is the head of the next), else None."""
    for n in range(min(len(last), len(first)), 2, -1):
        if last.endswith(first[:n]): return last + first[n:]
    return None


def stitch(pages):
    """Join the pages of one box run: a page's leading lines already at the end of the run are dropped, a first line that continues the last line (the typewriter caught mid-line) is merged into it, and the lines are joined with a space."""
    out = []
    for page in pages:
        lines = [l for l in str(page).split("\n") if l.strip()]
        if not lines: continue
        if out and (merged := _extends(out[-1], lines[0])) is not None:
            out[-1] = merged; lines = lines[1:]
        for n in range(min(len(lines), len(out)), 0, -1):  # the longest run of whole lines this page repeats
            if lines[:n] == out[-n:]: lines = lines[n:]; break
        out += lines
    return " ".join(out)


class _Act:
    def __init__(self, env, s):
        self.env, self.s, self.keys, self.cells = env, s, [], {(s.map.area, tuple(s.map.pos))}
        self.layout, self.stall, self.moved, self.cut, self.new_text = s.view.layout, 0, False, False, False
        self.stop, self.read, self.reread = "", [], []  # stop: the edge and reason an explore ended on; read: texts read since this decision began; reread: ones the run had already read
        self.alarm, self.battle, self.low = "", False, health(s.readings, "you")  # alarm: battle_end | low_health, set by the readouts after a press; battle: an enemy health was read
        self.battle, self.low = health(s.readings, "enemy") is not None, self.low is not None and self.low < LOW
        self.asked, self.seen, self.heard = None, 0, 0  # the edge the interact button was last pressed on (what it showed and the menu it opened are stored on it), and the texts and re-reads counted so far
        self.info = ""  # said on the journal line (to_cell: the cell could not be reached)
        self.tried = None  # (cell, direction, view position before) of a move press that opened a text box: carry_out tells afterwards whether the player was turned back
        self.batch, self.surprised = False, False  # batch: inside an explore, where the no-new-cell stall rule does not apply; surprised: a press went against a settled prediction
        self.stepped = 0  # cells a step moved
        self.word = ""  # the result line's wording when a status says more than its name (beside (target is a wall), nothing there to use)
        self.events = []  # what the game did, in order, in words for the result line: said a text, said one again
        self.nomove, self.dead = 0, False  # nomove: move presses in a row that changed no pixel; dead: NOTHING of them, so the walk is over

    def press(self, key):
        """One press, then wait for the screen to settle. World presses go to the look table and the map; returns moved | blocked | event | cut."""
        s, env, world = self.s, self.env, self.s.view.layout == "open"
        seen = _screen(s) if getattr(s, "menus", None) is not None else None  # the screen before the press: the press record classifies by it
        before, ahead, under = s.frame, None, s.map.under()
        if key in DELTA and world: ahead = s.view.cells[4 + DELTA[key][1]][4 + DELTA[key][0]]
        sure = s.looks.expect(ahead, key, under=under, pair_only=True) if ahead is not None and under else None
        eye, at = getattr(s, "eyes", None), None  # the net's chance: kept only for a look this run has never tested
        if key in DELTA: at = (PLAYER[0] + DELTA[key][0], PLAYER[1] + DELTA[key][1])
        guess = eye.chance(before, *at) if eye and ahead is not None and at and before is not None and not s.looks.tested(ahead) else None
        env.press(key, 16); settle = wait_settled(env); self.keys.append(key)
        s.frame, view = settle.frame, s.senses.view(settle.frame)
        out = outcome(before, s.frame, key, settle.blank_seen) if key in DELTA else ("cut" if settle.blank_seen else "event")
        if key in DELTA and hasattr(before, "convert"):  # no pixel changed at all: not a bump against a wall, a screen that ignores the press
            self.nomove = self.nomove + 1 if ImageChops.difference(before.convert("RGB"), s.frame.convert("RGB")).getbbox() is None else 0
            if self.nomove >= NOTHING: self.dead, self.info = True, "nothing moved"
        if eye and ahead is not None and at and before is not None and out in ("moved", "blocked", "cut"):
            eye.label(before, *at, out)  # what this press taught
            if guess is not None: eye.score(s.step, key, ahead, guess, out)  # the honest self-score row
        if sure and sure[1] >= .9 and sure[2] >= 5 and out != sure[0]: self.surprised = True  # a settled pair did something else
        if world or out == "cut" or view.area_cut:  # a blank only the scroll tracker saw starts its count again: the map must hear of it (a computer switched off put the player 14 cells away)
            if not world: s.map.view = s.view  # the press was made on a box: what it opens or closes is a screen, not a way out
            if ahead is not None and not s.map.boxed: s.looks.record(ahead, key, out, place=s.map.area, cell=s.map.pos, step=s.step, under=under)
            s.map.moved(key, out, view, s.step, frame=s.frame)
        s.view = view
        if s.watch: s.readings = s.watch.read(s) if view.layout != "open" else []; self.watching()
        self.cut |= out == "cut" or view.area_cut
        self.moved |= out == "moved"
        here = (s.map.area, tuple(s.map.pos))
        if here in self.cells and view.layout == self.layout and out != "event": self.stall += 1
        else: self.stall = 0
        self.cells.add(here)
        if seen is not None:  # learned passively: logged, not shown
            after = _screen(s); on_menu = after[0] == "menu" and not keyboard(s)
            s.menus.note(seen[0], seen[1], seen[2], key, after[0], after[1], _effect(s, key, out, seen, after), s.step, rows_after=[e[2] for e in menu(s)[1]] if on_menu else None)
        return out

    def watching(self):
        """The readouts after a press: the battle ending (the layout back to open after an enemy health was read) and own health falling below LOW wake the decider."""
        rs = self.s.readings
        self.battle |= health(rs, "enemy") is not None
        if self.battle and self.s.view.layout == "open": self.alarm = "battle_end"
        own = health(rs, "you")
        if own is not None and own < LOW and not self.low and not self.alarm: self.alarm = "low_health"

    def stalled(self): return self.stall >= NO_PROGRESS and not self.batch

    def go(self, goal, who=None):
        """Walk to `goal` (an area cell) by Map.route, which avoids every wall bumped so far, in this walk and in earlier decisions. Re-routes after each bump.
        `who`: the track of a sprite to walk up to; the goal is where it stands after each press, so one that walks on is followed."""
        mp = self.s.map
        for _ in range(WALK + len(mp.route(goal) or ())):  # a far goal is a long walk, not a stuck one
            if self.stalled(): return "stalled"
            if who in mp.tracked: goal = tuple(mp.tracked[who][0].pos)
            if tuple(mp.pos) == tuple(goal): return "arrived"
            path = mp.route(goal, avoid=mp.danger() - {tuple(goal), tuple(mp.pos)}) or mp.route(goal)  # around stairs and mats when there is a way round
            if not path: return "no_route"
            at, view_at = tuple(mp.pos), tuple(self.s.view.pos)
            out = self.press(path[0])
            if self.dead: return "blocked"
            if kind(self.s) == "text": self.tried = (at, path[0], view_at)  # a text the walk opened on the way: if the game then walks the player back, `turned` closes this edge (gemma_ledger3_1211 re-walked into Oak's stop 12 times)
            if kind(self.s) != "world": return "event"  # a box or menu the walk itself opened (Oak's "Don't go away"): stop pressing into it
            if out == "cut" and len(path) > 1: return "cut_on_way"  # a way out under the route, not the target: not arrived
            if out in ("event", "cut"): return out
            if out == "blocked" and len(path) == 1: return "beside"  # bumped into the target itself: now facing it
        return "cap"

    def edge(self, at, d, ask=False):
        """Walk to cell `at` and press `d` there. Returns moved | blocked | cut | event | text, or the walk's status if it did not arrive. A walk never presses the interact button; `ask` (a chosen `talk`
        option only): once, facing what the press bumped."""
        status = self.go(at)
        if status != "arrived": return status
        start = tuple(self.s.view.pos); out = self.press(d)
        if kind(self.s) == "text": self.tried = (tuple(at), d, start); return "text"  # a text the walk itself opened is read and closed by `advance`: the walk ends
        return self.ask(at, d) if ask and out == "blocked" else out

    def ask(self, at, d, advance=True):
        """The interact button, once, facing a thing just bumped: tallied for the pair (look stood on, look ahead) and on the edge, with the text it showed."""
        s = self.s; under, ahead = s.map.under(), s.view.cells[4 + DELTA[d][1]][4 + DELTA[d][0]]
        look = s.map.faced(at, d) or ahead  # what is learned about the thing is kept under its own picture: facing up, the player's head covers part of it on screen (a wall pressed 4 times was never learned)
        who = any(t.area == s.map.area and tuple(t.pos) == (at[0] + DELTA[d][0], at[1] + DELTA[d][1]) for t, _ in s.map.tracked.values())  # a person's words name places they talk about, not where they stand
        seen = len(s.texts); self.press("A"); opened = kind(s) != "world"
        out = "text" if opened else "none"
        s.looks.record(ahead, "A", out, place=s.map.area, cell=at, step=s.step, under=under)
        if out == "text": s.map.confirm(s.map.area, (at[0] + DELTA[d][0], at[1] + DELTA[d][1]))  # a sprite the press faced that showed text is that kind
        e = s.map.edge(s.map.area, at, d); e.asked[out] += 1
        if out == "none": s.map.nothing(s.map.area, at, d, s.step)  # the faced cell is empty from now on
        if out == "text": e.none_at = 0
        self.asked, self.seen, self.heard = e, seen, len(s.reread)
        if advance: self.advance(opened_by="facing")  # a sweep leaves the box open: it stops at it and wakes the decider (carry_out calls `note` once the box is closed)
        if out == "text" and len(s.texts) > seen and not who: s.map.unnamed.append((s.map.area, (at[0] + DELTA[d][0], at[1] + DELTA[d][1]), stitch(s.texts[seen:])))  # what a fixed thing says may name a place (run._names)
        self.note(); s.map.known.did(look, out, (s.texts[seen] if len(s.texts) > seen else e.said) if out == "text" else "", (s.map.area, at[0] + DELTA[d][0], at[1] + DELTA[d][1]))  # its first page: a sign's heading
        return out

    def note(self):
        """After the box closed: what the interact button showed, stored on its edge (a text identical to the one before is a re-read: it adds nothing to what the source says),
        and the menu it opened, if one is on screen."""
        e, s = self.asked, self.s
        if e is None: return
        if len(s.texts) > self.seen: e.again += bool(e.said) and _key(s.texts[-1]) == _key(e.said); e.said, e.read_at = s.texts[-1], s.step
        elif any(_key(t) == _key(e.said) for _, t in s.reread[self.heard:]): e.again += 1; e.read_at = s.step
        self.seen, self.heard = len(s.texts), len(s.reread)
        if kind(s) == "menu": e.opens = list(dict.fromkeys(m[2].rstrip("? ") for m in menu(s)[1]))[:6]

    def advance(self, opened_by="", tail=False):
        """Press A through a box with no choice until it closes, a choice appears, or the cap; every new page is read into s.texts and the run becomes one conversation record."""
        s, pages, again = self.s, [], []
        for _ in range(ADVANCE):
            if kind(s) != "text" or self.stalled(): break
            reading = s.letters.read(s.view.glyphs); text = clean(reading.text)
            if text and text not in s.texts[-SEEN_TEXTS:]:
                s.texts.append(text); self.read.append(text); self.new_text = True; pages.append(text)
                if s.map.area: s.text_places.append((text, s.map.area, tuple(s.map.pos), s.map.facing))
                if reading.unknown: s.unread.append((s.frame, s.view.glyphs, frozenset(s.view.glyphs[r][c] for r, c in reading.unknown)))
                _cleared(s)
            elif text: s.reread.append((s.step, text)); self.reread.append(text); again.append(text)  # a text read again: an objective quoting it was already carried out
            self.press("A")
        if pages: _said(s, pages, opened_by or ("walking" if self.tried else "by itself"), tail)
        if pages: self.events.append(f"said '{_line(stitch(pages))}'")
        elif again:
            n = sum(t == again[0] for _, t in s.reread) + 1
            self.events.append(f"said again '{_line(again[0])}' ({n}{'th' if 10 < n % 100 < 14 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')} time)")
        if pages: s.said_tail = kind(s) == "text"  # the box was left up: its tail belongs to this record

    def turned(self):
        """After the box closed: the move press that opened a text left the player where it started or behind (the odometer saw the walk back): the edge remembers it, with the text."""
        said = self.read or self.reread  # a text seen before turns the player back just the same (Oak's 'Don't go away' every time)
        if not self.tried or not said or kind(self.s) != "world": return
        at, d, start = self.tried; now = tuple(self.s.view.pos)
        if (now[0] - start[0]) * DELTA[d][0] + (now[1] - start[1]) * DELTA[d][1] <= 0: self.s.map.turn_back(self.s.map.area, at, d, said[-1], again=not self.read)

    def repeat(self, move):
        """Rounds of one move (back to the main battle menu if needed, the move menu, the move, the battle's text read and logged as advance does) until the battle ends,
        own health is low, a choice screen is neither of the two menus, the enemy bar did not drop for NO_EFFECT rounds in a row, or ROUNDS."""
        s, idle = self.s, 0
        def row(name):
            return next(({"row": e[0], "col": e[1], "text": e[2]} for e in menu(s)[1] if _key(e[2]) == _key(name)), None)
        for _ in range(ROUNDS):
            self.advance()
            if self.alarm: return self.alarm
            if kind(s) != "menu": return "choice"
            enemy, own = health(s.readings, "enemy"), health(s.readings, "you")
            if not row(move) and row(FIGHT): self.pick(row(FIGHT))
            if not row(move): return "choice"  # neither the main battle menu nor the move menu
            self.pick(row(move)); self.advance()
            e, o = health(s.readings, "enemy"), health(s.readings, "you")
            drop = None if enemy is None or e is None else round(enemy - e, 3)
            if drop is not None: s.watch.log_move(s.step, move, next((r.value for r in s.readings if r.kind == "name" and r.owner == "enemy"), ""), drop, None if own is None or o is None else round(own - o, 3))  # a round the battle ended in has no after reading
            idle = 0 if drop and drop > 0 else idle + 1
            if idle >= NO_EFFECT: return "no_effect"
        return "cap"

    def to_last(self):
        """Move the cursor to the last cell of a text-entry grid, reading the screen after each press; stops when it is there or a press moves nothing."""
        s = self.s
        for _ in range(40):
            kb, at = keyboard(s), cursor_at(s)
            if not kb or at is None: return
            goal = (kb[-1][0], kb[-1][1].rstrip().rfind(" "))  # the cursor stands one glyph left of the last cell
            if at == goal: return
            self.press(("DOWN" if at[0] < goal[0] else "UP") if at[0] != goal[0] else "RIGHT" if at[1] < goal[1] else "LEFT")
            if cursor_at(s) == at: return

    def to_char(self, ch):
        """Move the cursor onto letter `ch` of a text-entry grid by arrows, reading the screen after each press (the cursor stands one glyph left of its cell).
        True when it is there; False when the grid has no such letter or a press moves nothing. Any game: only the grid's own glyphs are read."""
        s = self.s
        for _ in range(GRID_PRESSES):
            kb = {r for r, _ in keyboard(s)}
            cells = [(r, c - 1) for r, row in enumerate(s.view.glyphs) if r in kb for c, g in enumerate(row) if s.letters.char(g) == ch]
            cells = cells or [(r, c - 1) for r, row in enumerate(s.view.glyphs) if r in kb for c, g in enumerate(row) if (s.letters.char(g) or "").upper() == ch.upper()]
            at = cursor_at(s)
            if not cells or at is None: return False
            goal = min(cells, key=lambda g: abs(g[0] - at[0]) + abs(g[1] - at[1]))
            if at == goal: return True
            self.press(("DOWN" if at[0] < goal[0] else "UP") if at[0] != goal[0] else "RIGHT" if at[1] < goal[1] else "LEFT")
            if cursor_at(s) == at: return False
        return False

    def type_name(self, text=""):
        """A text-entry screen: each letter of `text` walked to and pressed (a letter the grid lacks is skipped; no text: A a few times), then the confirm that changed this layout
        before (counted per layout), else START, else the grid's last cell; the first that changes the layout is kept."""
        s = self.s; lay = s.view.layout; tally = s.confirms.setdefault(lay, Counter())
        for ch in str(text or "")[:NAME_MAX]:
            if ch.strip() and self.to_char(ch): self.press("A")
        if not text:
            for _ in range(TYPED): self.press("A")
        for how in sorted(("START", "last"), key=lambda h: -tally[h]):
            if how == "START": self.press("START")
            else: self.to_last(); self.press("A")
            if s.view.layout != lay: tally[how] += 1; break
        return "typed"

    def pick(self, target):
        _, entries = menu(self.s)
        here = next((e for e in entries if e[3]), None)
        if here:
            dr, dc = target["row"] - here[0], target["col"] - here[1]
            for key in ["DOWN" if dr > 0 else "UP"] * abs(dr) + ["RIGHT" if dc > 0 else "LEFT"] * abs(dc): self.press(key)
        self.press("A")

    def pick_far(self, path, name):
        """Carry out a learned way (menus.path) to a row on another menu: each step presses B, or picks its row when that row is on screen; after each step the wanted row
        is picked once it is on screen. Anything not as learned (no such row, another menu than the step leads to) stops it: no A is pressed on a row it did not find."""
        for step, to in path:
            if step == "B": self.press("B")
            elif here := card.entry(self.s, step): self.pick(here)
            else: break
            if card.menu_key(self.s) != to: break
            if target := card.entry(self.s, name):
                self.pick(target); self.info = f'went to the menu with "{name}" first'
                return "picked"
        self.word = f'the way to "{name}" was not as before'
        return "lost"

    def leg(self, at, d):
        """Walk to the exit cell `at` of this area and press `d`: cut (into the next area), event (a box or battle opened), or route_failed (the exit did not cut; it is tallied). Else the walk's status."""
        status = self.go(at)
        if status != "arrived": return status
        out = self.press(d)
        if out == "cut": return "cut" if self.s.view.layout == "open" else "event"
        if out == "event": return out
        self.s.map.fail(self.s.map.area, at, d)
        return "route_failed"

    def travel(self, t):
        """Carry out a destination: cross areas over recorded exits (a leg each), then the last stretch. Returns arrived | done | the status that stopped it."""
        mp = self.s.map
        for _ in range(LEGS):
            if mp.area == t.area: break
            trip = mp.trip(t.area)
            if not trip or not trip[1]: return "no_route"
            status = self.leg(*trip[1][0][1:])
            if status != "cut": return status
        else: return "cap"
        if t.kind == "frontier": return self.sweep(lambda: next((u for u in mp.untried() if mp.bearing(*u[1:]) == t.bearing), None), True)
        if t.kind == "exit": status = self.leg(t.pos, t.dir); return "arrived" if status == "cut" else status
        if t.kind == "talk": out = self.edge(t.pos, t.dir, ask=True); return "arrived" if out in ("moved", "cut", "text", "none") else out
        if t.pos is None: return "arrived"
        status = self.go(t.pos)
        if t.walk and status == "cut": return "arrived" if self.s.view.layout == "open" else "event"  # a door or stairs walked through: the trip is done
        if status == "beside" and t.kind == "thing" and not t.walk: self.ask(mp.pos, mp.facing)
        elif status == "arrived" and t.dir and mp.facing != t.dir: self.press(t.dir)  # face the thing the text came from
        return status

    def to_cell(self, cell):
        """Walk to the screen cell the decider named ('C4': column letter, row number of the gridded picture) and press A once, facing it if it stopped the walk."""
        c, r = ord(str(cell)[:1].upper()) - 65, int(str(cell)[1:] or 0) - 1
        if not (0 <= c < COLS and 0 <= r < ROWS): return "no_such_cell"
        mp = self.s.map; status = self.go(mp._cell(c, r))
        if status == "no_route":
            area, at = mp.area, tuple(mp.pos)
            self.info = f"cannot reach {cell} ({'no route' if mp.believe(area, mp._cell(c, r))[0] in ('floor', 'door', 'stairs') else 'outside the known place'})"
            self.s.unreached = (area, at, [str(cell).upper()])
        if status == "beside": self.ask(self.s.map.pos, self.s.map.facing)
        return status

    def passing(self):
        """(key, cell) of the nearest thing on screen that may have something new to say or give (Map.to_try: a sign, a person, an item, what one like it answered, and what is not known
        yet: a look is found out by trying it, not by how it looks), tried once by exploring; else None.
        Checking one by one was left to the decider: 37 of 80 decisions went to it in one run, and over half of 129 checks gave nothing."""
        mp = self.s.map; (x, y), near = mp.pos, []
        for rank, n, at, look, i in mp.to_try():
            key = i if i is not None else (mp.area, at)
            if i is not None and mp.known.rows.get(look, {}).get("kind") != KINDS[2] and any(a == mp.area and abs(c[0] - at[0]) + abs(c[1] - at[1]) <= ROAM for a, c in mp.talked): continue  # likely the one talked to before
            if (rank <= 2 or i is None and mp.known.readable(look)) and abs(at[0] - x) <= PLAYER[0] and abs(at[1] - y) <= PLAYER[1] and n <= COLS and key not in mp.gave_up: near.append((n, key, at))
        return min(near, key=lambda t: t[0])[1:] if near else None

    def sweep(self, pick, front=False):
        """Test untried edges, `pick()` of them nearest first, again and again. What it comes by and does not know yet is checked on the way (`passing`); a choice or a battle is a stop. `front`: a trip along a bearing,
        which also ends on new text, a newly seen door, stairs, person or sign, and FRONT_IDLE edges in a row that bring no new cell."""
        mp, idle = self.s.map, 0
        size, things = (lambda: sum(len(a.cells) for a in mp.areas.values())), (lambda: sum(t.kind in SEEN for t in mp.things()))
        self.batch, known, tested = True, things(), set()
        for _ in range(BATCH):
            if thing := self.passing():  # once: one that cannot be reached is not tried again
                home = mp.area; mp.gave_up.add(thing[0]); self.check(thing[1])
                if type(thing[0]) is not tuple: mp.talked.add((home, tuple(mp.tracked[thing[0]][0].pos) if thing[0] in mp.tracked else tuple(thing[1])))
                if self.dead or kind(self.s) != "world" or mp.area != home: self.stop = "stopped at a thing it tried"; return "done"
                self.word = ""; continue
            todo = pick()
            if not todo: return "done"
            if todo[1:] in tested: self.stop = f"stopped at {todo[1]} {todo[2]}: pressed already, still untried"; return "done"  # every pick is really tested once: no spinning on one edge
            tested.add(todo[1:])
            grown = size(); out = self.edge(*todo[1:])
            if self.dead: self.stop = f"stopped at {todo[1]} {todo[2]}: nothing moved"; return "blocked"
            why = "surprise" if self.surprised else out if out not in ("moved", "blocked", "none", "beside") else "choice" if kind(self.s) != "world" else ""
            if why: self.stop = f"stopped at {todo[1]} {todo[2]}: {why}"; return "done" if front and out == "cut" else out
            idle = 0 if size() > grown else idle + 1
            if front and (self.new_text or things() > known or idle >= FRONT_IDLE): self.stop = f"stopped at {todo[1]} {todo[2]}: " + ("text" if self.new_text else "thing" if things() > known else "no new cells"); return "done"
        return "cap"

    def explore(self, t):
        """Untried edges, by lead: the place asked (else this place when it has some, else the nearest place with some, by Map.trip), only the side asked if
        one was. A name from a sign is worked on as the part of the area it names, or, when it was only read on a sign, toward where it likely lies (Map.pool).
        The lead is kept in s.lead for the state. With nothing untried anywhere: this room's rim, as before.
        No place and no side asked: this place first, interest first: the things it passes by (checked as the sweep checks them), then the nearest door not gone through (`enter`),
        and only then its untried edges. A door that did not open is one bump: up to DOORS of them in one decision (vb5_1 spent a whole decision on each)."""
        mp, side = self.s.map, t.get("side"); home, name = mp.target(t["place"]) if t.get("place") else (None, None); asked = name or home; home0 = mp.area
        if not t.get("place") and side is None:
            if self.passing(): return self.sweep(lambda: None)  # the things checked in passing; nothing to pick, so the decider chooses again after them
            for _, door in mp.unentered()[:DOORS]:  # a door that did not open costs one bump: the next one in the same decision
                if (status := self.enter(door)) != "done" or mp.area != home0 or kind(self.s) != "world" or self.new_text: return status
            if self.info.startswith("door"): self.info += "; then untried edges"
        has = lambda a: any(side in (None, SIDE[d]) for _, _, d in mp.pool(a, name if a == home else None, start=mp.last_pos(a)))
        place = home or (mp.area if has(mp.area) or self.passing() else min((a for a in mp.areas if a != mp.area and (trip := mp.trip(a)) and has(a)), key=lambda a: mp.trip(a)[0], default=None))
        if place is None and mp.rim(): return self.sweep(lambda: (mp.rim() or [None])[0])  # nothing unknown left anywhere: the room's edge, odd-looking cells first
        place = place or mp.area  # not even an edge of this room is left: say so (and what is not checked) below
        if not has(place) and not (place == mp.area and self.passing()):  # asked for a place (or side) with nothing untried: say so, and where there is some
            some = sorted((round(mp.trip(a)[0]), a) for a in mp.areas if a != place and has(a) and mp.trip(a))
            marks = {tuple(c): m for m, c in ((mp.shown or {}).get("marks") or {}).items()} if place == mp.area else {}
            things = [marks.get(tuple(c), "") for c in mp.leads(place)["things"]]
            self.info = self.word = (f"no untried edges left in {asked or place}" + (f" {side}" if side else "")
                                     + (f"; {len(things)} thing{'s' * (len(things) != 1)} not checked there" + (f" ({' '.join(m for m in things if m)}: check)" if any(things) else "") if things else "")
                                     + ("; places with untried edges: " + ", ".join(f"{a} (about {max(1, n)} steps)" for n, a in some[:3]) if some else ""))
            return "done"
        old = self.s.lead or {}
        self.s.lead = {"place": place, "side": side, "since": old["since"] if (old.get("place"), old.get("side"), old.get("name")) == (place, side, name) else self.s.step, "name": name}
        if place != mp.area:  # another place: a place asked for is reached and the decider sees it (vb12_1 walked into Oak's lab and straight out over its edges); one explore chose goes on to its edges
            if (status := self.travel(card.Dest("place", place))) != "arrived" or home: self.info = self.info or (f"arrived in {place}" if status == "arrived" else ""); return status
        return self.sweep(lambda: next((u for u in mp.pool(mp.area, name) if side in (None, SIDE[u[2]])), None))

    def enter(self, cell):
        """Walk to the door `cell` (Map.unentered) from its nearest reachable neighbour, step onto it, then keep pressing that way until a cut (a new place) or a bump.
        A door that did not cut is kept in `Map.no_door`, so explore does not come back to it; `info` says which."""
        mp, area = self.s.map, self.s.map.area; reach = mp.reach(area)
        x0, y0 = (mp.shown or {}).get("origin", (0, 0))
        mark = next((m for m, c in ((mp.shown or {}).get("marks") or {}).items() if tuple(c) == tuple(cell)), f"({cell[0] - x0},{cell[1] - y0})")
        sides = [(d, (cell[0] - v[0], cell[1] - v[1])) for d, v in DELTA.items() if (cell[0] - v[0], cell[1] - v[1]) in reach]
        if not sides: return "done"  # no side reachable from here: the door list was made before this decision's walks moved the player (vb25_1 crashed at 18)
        d, stand = min(sides, key=lambda t: reach[t[1]])
        status = self.go(stand)
        if status != "arrived": return status
        self.step(d, 9)
        if mp.area != area: self.info = f"went in at {mark}"
        else: mp.no_door.add((area, tuple(cell))); self.info = f"door {mark} did not open"
        return "done"

    def step(self, d, n):
        """Up to `n` presses of `d`, stopping at a bump, a cut, a text or a menu. arrived: all n moved; stopped_short: some moved (`self.stepped` cells); else the press that stopped it."""
        doors = self.s.map.danger() - self.s.map.arrivals(self.s.map.area)  # the cells a known way out walks into, and the door walked out of
        for _ in range(n):
            ahead = (self.s.map.pos[0] + DELTA[d][0], self.s.map.pos[1] + DELTA[d][1])
            if ahead in doors:  # a step is a straight walk, never a crossing: walk_to the way out's letter goes through it (one60_3 stepped into a house door 9 times)
                x0, y0 = (self.s.map.shown or {}).get("origin", (0, 0)); mark = next((g for c, g in (self.s.map.shown or {}).get("glyphs", {}).items() if c == ahead), "")
                self.word = f"stopped before a way out at ({ahead[0] - x0},{ahead[1] - y0}){' ' + mark if mark else ''}: walk_to it to go through"; return "stopped_short"
            out = self.press(d)
            if out == "moved": self.stepped += 1
            if out != "moved" or self.dead or kind(self.s) != "world": break
        if out == "blocked" and not self.stepped:
            x0, y0 = (self.s.map.shown or {}).get("origin", (0, 0)); ax, ay = self.s.map.pos[0] + DELTA[d][0], self.s.map.pos[1] + DELTA[d][1]
            self.word = f"blocked at once by a wall at ({ax - x0},{ay - y0})"
        return "arrived" if self.stepped >= n else "stopped_short" if self.stepped else out

    def use(self, d):
        """Face `d` (a press that bumps only turns the player) and press A once. No text opened: nothing there to use."""
        if self.s.map.facing != d and self.press(d) != "blocked": self.word = "nothing there to use"; return "moved"  # the press walked: nothing was right there
        if self.ask(self.s.map.pos, d) == "none": self.word = "nothing there to use"
        return "arrived"

    def check(self, cell):
        """Go beside the thing on `cell` (a map cell), face it and press A once. A sprite is followed step by step (`go`), and tried again when it walked off before the press, CHASE tries."""
        mp = self.s.map; sprites = lambda: {i: tuple(t.pos) for i, (t, _) in mp.tracked.items() if t.area == mp.area}; off = lambda i: abs(at[i][0] - cell[0]) + abs(at[i][1] - cell[1])
        if tuple(cell) not in sprites().values():
            x0, y0 = (mp.shown or {}).get("origin", (0, 0)); status = self.to(cell[0] - x0, cell[1] - y0)
            if status == "arrived": self.word = "nothing solid there: you stand on it"
            if status != "beside": return status
            self.word = "" if self.ask(mp.pos, mp.facing) == "text" else "pressed A at it: nothing"
            return "arrived"
        for _ in range(CHASE):
            at = sprites(); who = min(at, key=off, default=None)
            if who is None or off(who) > 2: self.word = "it is not there any more"; return "done"
            status = self.go(at[who], who); cell = sprites().get(who, at[who]); x, y = mp.pos; dx, dy = DELTA[mp.facing]
            if status == "no_route": self.word = "no known way to it"
            if status not in ("beside", "arrived"): return status
            if status == "beside" and (x + dx, y + dy) == cell:
                look = self.s.view.cells[PLAYER[1] + dy][PLAYER[0] + dx]
                if self.ask(mp.pos, mp.facing) == "text": self.word = ""; return "arrived"
                if self.s.view.cells[PLAYER[1] + dy][PLAYER[0] + dx] == look: self.word = "pressed A at it: nothing"; return "arrived"  # it stood still and had nothing to say
        self.word = "it keeps walking away"; return "done"

    def to(self, x, y):
        """Walk to the map cell (x, y) of the last Map.ascii; a door or stairs on the way out cuts and ends the walk. A wall or a person is not walked onto: the walk
        ends on the cell beside it (status beside, the wording in `word`)."""
        x0, y0 = (self.s.map.shown or {}).get("origin", (0, 0)); cell = (x0 + x, y0 + y)
        if e := exit_at(self.s.map.shown, cell): status = self.leg(e.pos, e.dir); return "arrived" if status == "cut" else status  # a way-out letter: through it
        if label := card.blocked(self.s, cell):
            stand = card.beside(self.s, cell)
            if stand is None: return "no_route"
            if stand != tuple(self.s.map.pos) and (status := self.go(stand)) != "arrived": return status
            d = next(k for k, v in DELTA.items() if (stand[0] + v[0], stand[1] + v[1]) == cell)
            if self.s.map.facing != d: self.press(d)  # a press into a solid cell only turns the player: now facing the target, so a use or A reaches it
            self.word = f"beside ({x},{y}) ({label}), facing {d} toward it"; return "beside"
        status = self.go(cell)
        return "arrived" if status in ("arrived", "cut") else status

    def run(self, option, keys, cell=None, args=None):
        k, t, a = option.kind, option.target, args or {}
        if k == "go": return self.to(a["x"], a["y"])
        if k == "step": return self.step(a["dir"], a["n"])
        if k == "use": return self.use(a["dir"])
        if k == "check": return self.check(t)
        if k == "buttons":
            for key in keys: self.press(key)
            return "pressed"
        if k == "leave": self.press("B"); return "pressed"
        if k == "pick":
            if "path" in t: return self.pick_far(t["path"], t["text"])
            self.pick(t); return "picked"
        if k == "type": return self.type_name(t or "")
        if k == "repeat": return self.repeat(t["text"])
        if k == "explore": return self.explore(t or {})
        if k == "cell": return self.to_cell(cell)
        if k == "rim": return self.sweep(lambda: (self.s.map.rim() or [None])[0])
        if k in DEST: return self.travel(t)
        return "no_such_option"


def then(s, wake, area):
    """The outcome of one decision, the first that holds, from signals already measured: a choice on screen, a refusal, a new place, no change, else moved on."""
    if kind(s) == "menu": return THENS[0]
    if getattr(s, "refused_now", False): return THENS[1]
    if s.map.area != area: return THENS[2]
    if wake is not None and wake.effects == ["no_change"]: return THENS[3]
    return THENS[4]


def _face(s):
    """The cell the player faces, or None."""
    d = DELTA.get(s.map.facing)
    return (s.map.pos[0] + d[0], s.map.pos[1] + d[1]) if d else None


def _faced(s):
    """What stands in the cell the player faces: a track is a person, anything else a thing."""
    cell = _face(s)
    if cell is None: return ""
    return "person" if any(thing.area == s.map.area and tuple(thing.pos) == cell for thing, _ in s.map.tracked.values()) else "thing"


def _line(text, n=70): return " ".join(text.split())[:n]


def _said(s, pages, opened_by, tail):
    """One conversation record: the pages of this box run stitched, how the box opened, who or what was faced, the speaker a leading NAME: gives.
    A box already up when the decision started continues the record it belongs to (its tail), keeping that record's `opened_by`."""
    text = stitch(pages)
    if not text: return
    if tail and getattr(s, "said_tail", False) and s.said:
        s.said[-1]["text"] = stitch([s.said[-1]["text"], text]); return
    m = SPEAKER.match(pages[0].split("\n")[0])
    cell = _face(s) if opened_by == "facing" else None
    s.said.append({"step": s.step, "at": s.step, "text": text, "opened_by": opened_by, "faced": _faced(s) if opened_by == "facing" else "",
                   "faced_cell": list(cell) if cell else [], "speaker": m.group(1).strip() if m else "", "area": s.map.area, "pos": list(s.map.pos), "then": ""})


def save_said(s):
    """Write the run's conversation records (with their outcome) to memory/said.jsonl."""
    folder = Path(s.map.folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "said.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in s.said), encoding="utf-8")


def _cleared(s):
    """A text read from another place or person answers a refusal: its mark goes (it is not the same refusal any more)."""
    here, marks = (s.map.area, tuple(s.map.pos), s.map.facing), getattr(s, "refused", None)
    for k, r in list((marks or {}).items()):
        if r["where"] != here: del marks[k]


def _sight(cells):
    """The screen's cells with the player's own cell blanked: the player's sprite and its facing are not a place to stand, and they differ between
    two visits to the same cell (the game turns the player as it walks it back)."""
    return tuple(tuple("" if (c, r) == PLAYER else look for c, look in enumerate(row)) for r, row in enumerate(cells))


def put_back(frame0, cells0, s):
    """The option ends where it started: no pixel differs, or the 9x9 cells look as they did (the odometer was fooled in s4 and thought the player had walked).
    A sprite that moved between the two visits is not a place: a cell of scroll moves a whole row or column of ground, a walk-back moves only the people."""
    if frame0 is not None and s.frame is not None and hasattr(frame0, "convert"):
        if ImageChops.difference(frame0.convert("RGB"), s.frame.convert("RGB")).getbbox() is None: return True
    if cells0 is None: return False
    return sum(x != y for before, after in zip(_sight(cells0), _sight(s.view.cells)) for x, y in zip(before, after)) <= SAME


def carry_out(env, sensed, option, keys=(), cell=None, args=None):
    s, act = sensed, _Act(env, sensed)
    began = kind(s)
    menu0 = _menu_now(s) if began == "menu" else None
    area, start, mpos = s.map.area, tuple(s.view.pos), tuple(s.map.pos)  # the option's own place: a refusal is measured against it, not the odometer (fooled in s4)
    frame0, cells0 = s.frame, s.view.cells  # the option's own screen: a walk the game walked back ends on it
    before = rows(s) if s.view.layout != "open" else None
    grid = bool(keyboard(s))  # a field is typed into on a grid already open: the rows a grid opening changes (its prompt) are not a typed field
    status = act.run(option, keys, cell, args)
    act.advance(); act.note(); act.turned()
    # a text opened and the player stood where the option started (a walk: on the same screen again): the game refused it. A text read again is the game saying it
    # again, so a refusal repeated counts. A walk is measured on its screen: the view's position is the option's own start position when the odometer is blind
    # (s4's cutscene), so it cannot say the player came back; a menu has no screen of its own to compare, and keeps the position.
    said = act.read or act.reread
    shift = s.map.relocate(s.view) if said and kind(s) == "world" else None  # the game walked the player after its text: the map follows the screen
    walked_back = option.kind in DEST and put_back(frame0, cells0, s)
    s.refused_now = bool(said and kind(s) == "world" and (walked_back if option.kind in DEST else tuple(s.view.pos) == start))
    if s.refused_now: getattr(s, "refused", {}).setdefault((okey(option.kind, option.target, s), area), {"said": said[0].split("\n")[0][:70], "where": (area, start, s.map.facing)})
    fld = typed(before, rows(s)) if before and grid and s.view.layout == act.layout else ""  # fixm_s1: a typed letter changed 1 glyph row and no effect measured it
    effects = [e for e, on in (("place_changes", act.cut), ("text_appears", act.new_text), ("screen_changes", s.view.layout != act.layout),
                               ("view_scrolled", act.moved and not (said and (walked_back or shift and tuple(s.map.pos) == tuple(mpos)))), ("text_field_changed", fld)) if on] or ["no_change"]
    unknown = [l for l in s.looks.unknown([l for row in s.view.cells for l in row]) if l not in s.asked] if s.view.layout == "open" else []
    new_layout = s.view.layout != "open" and s.view.layout not in s.layouts
    word = act.word or {"beside": "beside (target is a wall)", "stopped_short": f"stopped short after {act.stepped} cells",
                        "cut_on_way": "walked through a way out on the way, before reaching the target"}.get(status, status)
    detail = f"{word}; {len(act.keys)} presses" + (f"; {act.stop}" if act.stop else "") + (f"; {fld}" if fld else "") + (f"; read {len(act.read)} texts: " + " | ".join(t.replace("\n", " ")[:40] for t in act.read[:3]) if len(act.read) > 1 else "")
    if act.alarm: why = act.alarm
    elif len(unknown) >= UNKNOWN or new_layout: why = "unknown"
    elif status == "route_failed": why = "route_failed"
    elif status == "lost": why = "surprise"  # a learned way to a row was not as before: nothing more was pressed
    elif act.dead: why = "blocked"  # the screen stopped changing under the presses: the walk is over, not finished
    elif status == "beside": why = "beside"  # the walk ended next to its target, not on it (even when its last press was the bump)
    elif status == "no_route" or (option.kind in (*DEST, "explore", "go", "step") and not act.moved and not act.cut and not act.new_text and act.keys): why = "blocked"
    elif act.surprised: why = "surprise"
    elif (option.kind in DEST or option.kind in ("cell", "go", "step")) and status in ("arrived", "done"): why = "arrived"
    elif act.stalled(): why = "no_progress"
    elif act.new_text: why = "new_text"
    elif act.cut or s.view.layout != act.layout: why = "screen_changed"
    elif status == "stopped_short": why = "stopped_short"
    else: why = "finished"
    game = list(act.events)  # what the game did, measured, whether or not it is new: the actor sees the game's reactions, not only progress
    if shift: game.append(f"walked you back to {s.map.at()}, where you started" if tuple(s.map.pos) == tuple(mpos) else f"moved you to {s.map.at()}")
    elif walked_back: game.append("put you back where you started")
    ended = kind(s)
    if ended != began and ended in OPENED: game.append(OPENED[ended])
    return Wake(why, effects, act.keys, detail, fld or act.info, _where(s, area, mpos, act.keys, status) if kind(s) == "world" else _cursor_words(s, menu0), "; ".join(game))


OPENED = {"menu": "a menu opened", "picture": "a full picture opened", "text": "a text box is open"}


ACTION = {"walk_to": "go", "step": "step", "use": "use", "check": "check", "explore": "explore", "type": "type", "pick": "pick", **{v: "buttons" for v in CONTROL}, "scroll": "buttons"}  # the list's verbs as the option kinds carry_out runs
MOVES = ("walk_to", "step", "explore")  # the movement verbs: an unknown wake (new looks) does not end their list
ON_LIST = ("arrived", "finished", "done", "pressed", "beside")  # wakes that leave the situation as the list expects: the next action runs (beside a sign or person: the use after it)


def action_text(a):
    """'walk_to (3,4)', 'step DOWN 2', 'use UP', 'confirm', 'scroll DOWN', 'pick "NEW GAME"': how an action reads in the journal."""
    v = a.get("do")
    if v == "walk_to" and a.get("mark"): return f"walk_to {a['mark']}" + (f" ({a['x']},{a['y']})" if "x" in a else "")
    return {"walk_to": f"walk_to ({a.get('x')},{a.get('y')})", "step": f"step {a.get('dir')} {a.get('n')}", "use": f"use {a.get('dir')}", "check": f"check {a.get('mark')}", "scroll": f"scroll {a.get('dir')}", "open_menu": "open menu",
            "explore": " ".join(["explore", *[str(a[x]) for x in ("place", "side") if a.get(x)]]), "type": f'type "{a.get("text")}"', "pick": f'pick "{a.get("row")}"'}.get(v, str(v))


def run_actions(env, s, actions, unit=lambda text, key, run: run()):
    """The free contract's list, in order: each action is carried out through carry_out as an option of its kind. An action that cannot run is skipped unpressed with its reason,
    and so is everything after it. The list stops after the first wake that changes the situation: not one of ON_LIST, or the area or the screen kind changed.
    `unit(text, key, run)` wraps each action (the journal entry) and returns its wake. Returns [(text, wake or None, result line)] for the actions run or skipped."""
    out = []
    for n, a in enumerate(actions, 1):
        verb, text, k = a.get("do"), action_text(a), ACTION.get(a.get("do"))
        why = ""
        if verb == "walk_to" and a.get("mark"):  # a mark of the last map: its cell in the map's numbers
            cell, (ax, ay) = ((s.map.shown or {}).get("marks") or {}).get(a["mark"]), (s.map.shown or {}).get("origin", (0, 0))
            if cell: a = {**a, "x": cell[0] - ax, "y": cell[1] - ay}; text = action_text(a)
            else: why = f"no mark {a['mark']} on the map"
        args = {x: a[x] for x in ("x", "y", "dir", "n") if x in a}
        target = None
        if why: pass
        elif k is None: why = "no such action"
        elif verb not in OFFER.get(card.screen_kind(s), ()): why = "not on this screen"
        elif verb == "type": target = str(a.get("text", ""))
        elif verb == "pick":
            row = str(a.get("row", ""))
            target = card.entry(s, row)
            if target is None and getattr(s, "menus", None) is not None and card.menu_key(s):  # a row on another menu: the learned way to it, if any
                path = s.menus.path(card.menu_key(s), row)
                target = {"path": path, "text": row} if path else None
            why = "" if target else "no such row"
        elif verb == "check":
            target = ((s.map.shown or {}).get("marks") or {}).get(a["mark"])
            why = "" if target else f"no mark {a['mark']} on the map"
        elif verb == "explore" and a.get("place"):
            target = {"place": a["place"], "side": a.get("side")}
            to = s.map.target(a["place"])
            why = "no such place" if not to else "" if to[0] == s.map.area or s.map.trip(to[0]) else "no known route there"
        elif verb == "explore": target = {"side": a.get("side")}
        elif k in ("go", "step", "use"):
            option = card.Option(n, k, text, None, "measured")
            # what cannot run (never the old path's loop breaker: the journal lines show repeats). With no drawn map the walk is in the map's own cells, and runs only if a route reaches it
            why = card.args(s, option, args) if k != "go" or s.map.shown else "" if s.map.route((a.get("x"), a.get("y"))) else "no known path"
        key = card.act_key(s, k, args) if k in ("go", "step", "use") else text
        if why:
            line = f"{text}: " + re.sub(r"[;.] [Pp]ick .*$", ".", why).rstrip(".")  # the old card's "pick another option" advice is not this contract's
            unit(text, key, lambda: Wake("skipped", ["no_change"], [], line, line))  # the reason is the line the journal shows
            return out + [(text, None, line)]
        start = (s.map.area, kind(s))
        option = card.Option(n, k, text, target, "measured")
        keys = (CONTROL[verb],) if verb in CONTROL else (a.get("dir"),) if verb == "scroll" else ()
        wake = unit(text, key, lambda: carry_out(env, s, option, keys, None, args))
        out.append((text, wake, wake.detail))
        looks = wake.kind == "unknown" and verb in MOVES  # new looks only: named before the next decision, so the rest of a movement list still runs
        if (wake.kind not in ON_LIST and not looks) or (s.map.area, kind(s)) != start: break
    return out


def settle_text(env, sensed):
    """The reflex at the start of a decision: advance a choiceless text box (battle text included) before the decider is asked. Its tail joins the record of the box it belongs to."""
    act = _Act(env, sensed); act.advance(opened_by="by itself", tail=True)
    return act.keys
