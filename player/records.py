"""Linked memory: records of people, places and objects (names, looks, where) and counted links between them. Evidence, never a flag: every belief is a count read as a majority,
a guess only adds, nothing is deleted. No RAM, no model except the caption call.
  records = Records(folder, looks)   see(s, model) each decision, hear(s) after texts, learn(s, data) from the reviewer, recognise / place -> (word, [(record, score)])"""
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from bench.executor import DELTA
from player import teacher
from player.review import _letters, _norm, _words, okname
from player.senses import COLS, PLAYER, ROWS

KINDS = ("person", "place", "object")
FLOOR, CLEAR, SURE, CONFIRMED = .5, .15, 1.1, 30  # guessed. a candidate scores at least FLOOR to count; the top is 'probably' when CLEAR ahead of the next, else 'maybe X or Y'; 'sure' = exact look + same area (>= SURE) seen 3 times, or confirmed within CONFIRMED steps
CTX, SEEN_SURE, SPLIT, STAND = .1, 3, 3, .8
JOIN, RECENT = 2, 20  # a standing sprite joins the person last seen within JOIN cells in this area in the last RECENT decisions  # context bonus per match; sightings for sure; contradicting names before a record splits; share of >= 3 votes a cell's look needs to be the majority
LABEL_KIND = {"person": "person", "object": "object"}


def _bump(d, k, n=1): d[k] = d.get(k, 0) + n


def _same(a, b):
    """Two names for one record: the same letters, or one a whole word of the other (OAK, PROF.OAK), or one inside the other when both are at least 4 letters."""
    p, q = _letters(a), _letters(b)
    return bool(p and q) and (p == q or p in {w.lower() for w in _words(b)} or q in {w.lower() for w in _words(a)} or (min(len(p), len(q)) >= 4 and (p in q or q in p)))


@dataclass
class Record:
    id: str; kind: str
    names: dict = field(default_factory=dict)  # name -> {source: count}; source: said | sign | mention
    looks: list = field(default_factory=list); caption: str | None = None  # the looks it has shown; the teacher's guess at its appearance
    where: dict = field(default_factory=dict)  # "area|x|y" -> sightings
    door: list | None = None; area: str | None = None  # an interior: the exit [area, x, y, dir] it hangs from; a place: its map area
    against: dict = field(default_factory=dict)  # a name that contradicted the names above -> times
    spot: list = field(default_factory=list)  # [area, x, y] where it was last seen
    last: int = 0; confirmed: int = -10 ** 6  # the step last seen; the step text or an exit last confirmed it
    runs: list = field(default_factory=list)  # the runs of the atlas that measured it (empty: this run's own)

    def seen(self): return sum(self.where.values())
    def name(self): return max(self.names, key=lambda n: sum(self.names[n].values()), default=None)  # the majority name


class Records:
    def __init__(self, folder, looks=None, atlas=None):
        """`atlas`: the atlas's records.json. Its records and links are loaded as guesses (ids P:/O:, links source guess); this run's own records are born beside them and never replace them."""
        self.file, self.looks, self.now = Path(folder) / "records.json", looks, 0
        self.recs, self.links, self.keys, self.place_of = {}, {}, {}, {}  # links: (a, relation, b) -> row; keys: what a sighting is bound to -> record id
        self.at_key, self.speaker, self.heard = {}, None, 0  # (area, cell) -> the key of what stands there; the record that spoke the last text
        if self.file.exists():
            doc = json.loads(self.file.read_text(encoding="utf-8"))
            self.recs = {r["id"]: Record(**r) for r in doc["records"]}; self.keys = doc["keys"]
            self.links = {(l["a"], l["relation"], l["b"]): l for l in doc["links"]}; self.place_of = {r.area: r.id for r in self.recs.values() if r.kind == "place"}
        if atlas and Path(atlas).exists():
            doc = json.loads(Path(atlas).read_text(encoding="utf-8"))
            for r in doc["records"]: self.recs.setdefault(r["id"], Record(**r))
            for l in doc["links"]: self.links.setdefault((l["a"], l["relation"], l["b"]), l)
            self.place_of.update({r.area: r.id for r in self.recs.values() if r.kind == "place"})

    def save(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"records": [asdict(r) for r in self.recs.values()], "links": list(self.links.values()), "keys": self.keys}, ensure_ascii=False), encoding="utf-8")

    # ---- records ----
    def new(self, kind, step, **kw):
        r = self.recs[f"R{len(self.recs) + 1}"] = Record(f"R{len(self.recs) + 1}", kind, last=step, **kw)
        return r

    def by_name(self, name):
        return next((r for r in self.recs.values() if any(_same(name, n) for n in r.names)), None)

    def name(self, rec, name, source, step=0):
        """Count a name for the record. A name unlike the ones it has contradicts them; the third time the contradicting name gets a record of its own (the latest look, the spot it was heard) and
        the sighting binds to it. Text naming a record confirms a guess link to a record of that name, and counts against guesses to others. Returns the record the name went to."""
        name = _norm(name)[:40]
        if not _letters(name): return rec
        if rec.names and not any(_letters(n) == _letters(name) for n in rec.names):
            _bump(rec.against, name)  # contradicts what the record is called: only counted until the third time
            if rec.against[name] < SPLIT: return rec
            old, rec = rec, self.new(rec.kind, step, looks=rec.looks[-1:], area=rec.area)
            for k, v in self.keys.items():
                if v == old.id and k == self.at_key.get(self.where_of(old)): self.keys[k] = rec.id
            self.speaker = rec.id if self.speaker == old.id else self.speaker
        _bump(rec.names.setdefault(name, {}), source)
        rec.confirmed = step
        for l in self.links.values():
            if l["a"] == rec.id and l["relation"] == "same_as" and l["source"] == "guess":
                t = self.recs.get(l["b"])
                if t and any(_letters(n) == _letters(name) for n in t.names): l.update(source=source, n=l["n"] + 1, last=step)
                else: l["against"] += 1
        return rec

    def where_of(self, rec):
        """(area, cell) of the spot the record was seen at most, or None."""
        return _area_cell(max(rec.where, key=rec.where.get)) if rec.where else None

    def of_area(self, area): return self.recs.get(self.place_of.get(area))

    # ---- links ----
    def link(self, a, relation, b, source, step=0):
        """Count one measurement of (a, relation, b). A text or a sighting confirms a guess; a guess never changes a measured link."""
        l = self.links.setdefault((a, relation, b), {"a": a, "relation": relation, "b": b, "source": source, "n": 0, "against": 0, "last": step})
        if source != "guess" and l["source"] == "guess": l["source"] = source
        if source != "guess" or l["source"] == "guess": l["n"] += 1; l["last"] = step
        return l

    def contradict(self, a, relation, b):
        if (a, relation, b) in self.links: self.links[(a, relation, b)]["against"] += 1

    def believed(self, l): return l["n"] > l["against"]  # read as a majority; nothing is deleted

    # ---- sight and map ----
    def see(self, s, model=None):
        """One decision's sightings: a record for each map area, and for each person or object on screen (a tracked sprite, a cell the look table labels, or a cell whose look differs from its stable majority)."""
        mp = s.map; self.now = step = s.step
        if not mp.area or mp.boxed: return
        self._places(mp, step)
        if s.view.layout != "open": return
        asked, area = 0, mp.areas[mp.area]
        for key, look, at, kind in self._sighted(s, area):
            c, r = at[0] - mp.pos[0] + PLAYER[0], at[1] - mp.pos[1] + PLAYER[1]
            if not (0 <= c < COLS and 0 <= r < ROWS): continue
            rec = self._stand(look, mp.area, at, kind, step) if key is None else self.recs.get(self.keys.get(key)) or self._born(key, look, mp.area, at, kind, step)
            if key is None: key = f"rec|{rec.id}"; self.keys[key] = rec.id
            if look not in rec.looks:
                for o in self.recs.values():  # a track that shows a second look: the record that bore that look is the same thing
                    if key.startswith("track|") and o is not rec and o.looks == [look]: self.link(o.id, "same_look", rec.id, "seen", step)
                rec.looks.append(look)
            _bump(rec.where, f"{mp.area}|{at[0]}|{at[1]}"); rec.last, rec.spot = step, [mp.area, *at]; self.at_key[(mp.area, at)] = key
            self.link(rec.id, "at", self.of_area(mp.area).id, "seen", step)
            if rec.caption is None and model and not asked and s.frame is not None and rec.seen() >= 2:  # captioned on the second sighting, not at birth
                asked += 1; rec.caption = teacher.caption(model, s.frame.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)).resize((64, 64)), rec.kind)

    def _born(self, key, look, area, at, kind, step):
        top = self.recognise(look, area, at, (kind,))
        rec = self.new(kind, step, looks=[look]); self.keys[key] = rec.id
        word, near = self.verdict(top)
        if word in ("sure", "probably"): self.link(rec.id, "same_as", near[0].id, "guess", step)  # looks like one seen before: a guess until text says so
        return rec

    def _stand(self, look, area, at, kind, step):
        """A standing sprite is the person last seen within JOIN cells in this area in the last RECENT decisions (every animation frame and facing is one person); else the best recognised at 'probably' or better; else new."""
        free = lambda r: r.last != step and r.kind == kind
        near = [r for r in self.recs.values() if free(r) and step - r.last <= RECENT and r.spot[:1] == [area] and abs(r.spot[1] - at[0]) + abs(r.spot[2] - at[1]) <= JOIN]
        if near: return max(near, key=lambda r: r.last)
        word, close = self.verdict([x for x in self.recognise(look, area, at, (kind,)) if free(x[0])])
        return close[0] if word in ("sure", "probably") else self.new(kind, step, looks=[look])

    def _sighted(self, s, area):
        """[(key, look, cell, kind)]: tracked sprites, labelled cells, and cells standing on a different look than their stable majority."""
        mp, out = s.map, []
        for t in mp.things():
            if "@" in t.id: out.append((f"cell|{t.area}|{t.pos[0]},{t.pos[1]}", t.look, t.pos, LABEL_KIND[t.kind]) if t.kind in LABEL_KIND else None)
            else: out.append((f"track|{t.area}|{t.id}", t.look, t.pos, LABEL_KIND.get(t.kind, "person")))
        for r in range(ROWS):
            for c in range(COLS):
                at = mp._cell(c, r); v = area.votes.get(at); look = s.view.cells[r][c]
                if (c, r) != PLAYER and v and sum(v.values()) >= 3 and area.cells.get(at) != look and v[area.cells[at]] >= STAND * sum(v.values()): out.append((None, look, at, "person"))
        return [o for o in out if o]

    def _places(self, mp, step):
        for a in mp.areas.values():
            rec = self.of_area(a.id)
            if not rec: rec = self.new("place", step, area=a.id, caption=a.caption); self.place_of[a.id] = rec.id
            if a.name and a.name not in rec.names: rec.names[a.name] = {"sign": 1}
            rec.caption = rec.caption or a.caption
            e = next((e for e in mp.edges.values() if e.to_area == a.id and e.area != a.id), None)
            if e and rec.door is None and self.of_area(e.area):
                rec.door = [e.area, *e.pos, e.dir]; self.link(rec.id, "inside", self.of_area(e.area).id, "seen", step)

    # ---- text ----
    def hear(self, s):
        """Each new text read facing a person or object (the interact press that opened it): that record said it."""
        for text, area, pos, facing in s.text_places[self.heard:]:
            ahead = (pos[0] + DELTA[facing][0], pos[1] + DELTA[facing][1]); rec = self.recs.get(self.keys.get(self.at_key.get((area, ahead))))
            if rec: self.speaker = rec.id; self.link(rec.id, "said", "text:" + _norm(text)[:60], "said", s.step)
        self.heard = len(s.text_places)

    def unnamed(self, n=5): return [f"{r.id} {r.kind}: {r.caption or 'no caption'}" for r in self.recs.values() if r.kind != "place" and not r.names][-n:]

    def learn(self, s, data):
        """The reviewer's speaker, facts (each already checked against the text) and guesses. Names from facts are 'mention'; the speaker's is 'said'."""
        spk = self.recs.get(self.speaker)
        if (sp := _norm(data.get("speaker") or "")) and spk and okname(sp) and sp == sp.upper(): self.name(spk, sp, "said", s.step)
        def named(n, k, quote, speaks=False):  # a name makes a record only with 3 or more letters, written in capitals in the quote
            return self.by_name(n) or (self.name(self.new(k if k in KINDS else "person" if speaks else "object", s.step), n, "mention", s.step) if okname(n) and _norm(n) in _norm(quote) and _norm(n) == _norm(n).upper() else None)
        for f in data.get("facts") or ():
            a, b = named(f["subject"], f.get("subject_kind"), f["quote"], _same(f["subject"], data.get("speaker") or "")), named(f["object"], f.get("object_kind"), f["quote"])
            if a and b: self.link(a.id, f["relation"], b.id, "said", s.step)
        for g in data.get("guesses") or ():
            r, t = self.recs.get(g["record"]), self.by_name(g["probably"])
            if r and t and r is not t and not r.names: self.link(r.id, "same_as", t.id, "guess", s.step)

    def named(self, target):
        """The records a lead's target names: the same name, or one inside the other when both are at least 4 letters."""
        return [r for r in self.recs.values() if any(_same(target, n) for n in r.names)]

    def lead(self, lead, step):
        """A lead links to the records its target names; a name no record has yet gets a record born from the text, so the lead resolves once it is seen."""
        t = lead.get("target", "")
        if okname(t) and not self.named(t): self.name(self.new("person", step), t, "mention", step)
        for r in self.named(t): self.link(lead["id"], "targets", r.id, "said", step)

    # ---- graded recognition ----
    def recognise(self, look, area=None, at=None, kinds=("person", "object")):
        """[(record, score)] best first: the best pixel share between `look` and the record's looks (1.0 exact; a partial match counts) plus a bonus for sightings in this area and at this cell."""
        out = []
        for r in self.recs.values():
            app = max((self.looks.similar(look, l) if self.looks else float(look == l) for l in r.looks), default=0)
            if r.kind in kinds and app:
                out.append((r, app + CTX * any(k.startswith(f"{area}|") for k in r.where) + CTX * (f"{area}|{at[0]}|{at[1]}" in r.where if at else 0)))
        return sorted(out, key=lambda x: -x[1])

    def verdict(self, ranked):
        """('sure' | 'probably' | 'maybe' | 'unknown', [records]): with any candidate above FLOOR the answer is never 'unknown'."""
        ranked = [x for x in ranked if x[1] >= FLOOR]
        if not ranked: return "unknown", []
        (top, score), close = ranked[0], [r for r, sc in ranked if ranked[0][1] - sc < CLEAR]
        if len(close) > 1: return "maybe", close[:2]
        if self.now - top.confirmed <= CONFIRMED or (score >= SURE and top.seen() >= SEEN_SURE): return "sure", [top]
        return "probably", [top]

    def place(self, view, mp):
        """(word, [(record, score)], via): areas by the share of cells agreeing at the best offset (+ a bonus for the one the last exit led to); with no overlap, the areas whose set of looks
        resembles the screen's, at most 'maybe'."""
        ranked = [(self.of_area(a), sh + CTX * bool(mp.came and mp.came.to_area == a)) for a, _, sh in mp.rank(view)]
        word, near = self.verdict([x for x in ranked if x[0]])
        if word != "unknown": return word, [x for x in ranked if x[0] in near], "overlap"
        shown = set(view.cells[r][c] for r in range(ROWS) for c in range(COLS))
        kinds = sorted(((self.of_area(a.id), len(shown & set(a.cells.values())) / len(shown | set(a.cells.values()))) for a in mp.areas.values() if self.of_area(a.id)), key=lambda x: -x[1])
        word, near = self.verdict(kinds)
        return ("maybe" if near else word), [x for x in kinds if x[0] in near], "kind"


def _area_cell(key): a, x, y = key.split("|"); return a, (int(x), int(y))
