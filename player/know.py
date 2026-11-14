"""The card and the planner read the linked memory (player/records.py): leads resolved through records, the where-line with how sure, people and things by name or caption,
and "what you know". Evidence only: a guess here adds a line or an option, never removes one. No model, no RAM."""
from types import SimpleNamespace

from bench.executor import DELTA

COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}
LINES, NEAR = 5, 3  # "what you know" lines at most; people and things listed


def _dist(a, b): return abs(a[0] - b[0]) + abs(a[1] - b[1])


def label(rec):
    """What the player can call a record: its majority name, else the teacher's caption, else its id."""
    return rec.name() or (f'the place that looks like "{rec.caption}"' if rec.kind == "place" and rec.caption else rec.caption) or rec.id


def phrase(word, recs):
    """'OAK' (sure), 'probably OAK', 'maybe OAK or GARY'."""
    return {"sure": "", "probably": "probably "}.get(word, "maybe ") + " or ".join(label(r) for r in recs[:2])


def where(s):
    """The place the player is in, by name or caption, with how sure: sure / probably / maybe. No coordinates."""
    mp, r = s.map, s.records
    here = (mp.area and mp.region()) or mp.area or "unknown place"
    cur = r and mp.area and r.of_area(mp.area)
    if not cur or s.view.layout != "open": return here
    word, near, _ = r.place(s.view, mp)
    recs = [x for x, _ in near]
    if not near: word, recs = "probably", [cur]
    elif cur not in recs: word, recs = "maybe", [cur, *recs]
    return (mp.region() or label(cur)) if word == "sure" else phrase(word, recs)


def _steps(s, area, pos):
    mp = s.map
    if area == mp.area: return _dist(pos, mp.pos) if pos else 0
    t = mp.trip(area)
    return t[0] if t else None


def resolve(lead, s):
    """(dest, recs): `recs` the records the lead's target names; `dest` the nearest of them that has been seen and can be reached, as SimpleNamespace(area, pos, steps, name, kind)
    (pos None: a place), or None: named but not seen yet (or no known route)."""
    r = s.records
    recs = r.named(lead.get("target", "")) if r else []
    best = None
    for rec in recs:
        w = (rec.area, None) if rec.kind == "place" and rec.area else r.where_of(rec)
        if not w: continue
        steps = _steps(s, *w)
        if steps is not None and (best is None or steps < best.steps): best = SimpleNamespace(area=w[0], pos=w[1], steps=steps, name=label(rec), kind="place" if rec.kind == "place" else "thing")
    return best, recs


def _speech(r, rec):
    said = [l for l in r.links.values() if l["a"] == rec.id and l["relation"] == "said"]
    return max(said, key=lambda l: l["last"])["b"].removeprefix("text:") if said else ""


def guess_of(r, rec):
    """The named record an unnamed one is believed to be (a guess link), or None."""
    return next((r.recs[l["b"]] for l in r.links.values() if l["a"] == rec.id and l["relation"] == "same_as" and l["source"] == "guess" and r.believed(l) and r.recs.get(l["b"]) and r.recs[l["b"]].names), None) if not rec.names else None


def near(s):
    """[(record, thing, steps, word)] of the people and things on screen the records know, nearest first."""
    r, mp, out = s.records, s.map, []
    if not r or not mp.area: return out
    for t in mp.things():
        rec = r.recs.get(r.keys.get(r.at_key.get((t.area, tuple(t.pos)))))
        if not rec or rec.last != r.now: continue
        word, close = r.verdict(r.recognise(t.look, t.area, tuple(t.pos), (rec.kind,)))
        out.append((rec, t, _dist(t.pos, mp.pos), "maybe" if guess_of(r, rec) else word if rec in close and len(close) == 1 else "probably" if not close else "maybe"))
    return sorted(out, key=lambda x: x[2])


def compass(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    return COMPASS["RIGHT" if dx > 0 else "LEFT"] if abs(dx) >= abs(dy) and dx else COMPASS["DOWN" if dy > 0 else "UP"] if dy else "here"


def people(s):
    """Lines for the nearest people and things: name or caption, how far, which way, what they last said, how sure."""
    r, out = s.records, []
    for rec, t, steps, word in near(s)[:NEAR]:
        g = guess_of(r, rec)
        who = f"maybe {label(g)}, {rec.caption or 'unnamed'}" if g else phrase(word, [rec]) if rec.names or word == "sure" else f"{rec.caption or 'someone unnamed'} ({word})"
        said = _speech(r, rec)
        out.append(f"{who}: {steps} steps {compass(s.map.pos, t.pos)}" + (f', last said "{said[:50]}"' if said else ""))
    return out


VERB = {"person": "talk to", "object": "check", "sign": "read", "door": "go through", "stairs": "take"}


def things(s, cap):
    """[(text, name, source, thing)]: one per person, object, sign, door and stairs believed on screen or remembered in this area, at most `cap`, built from the records:
    what it is (name, or caption with a guess), how far and which way, what it said last time and how often it was checked (a door: where it leads). Ordered: named in an open lead, never checked, nearest."""
    mp, r = s.map, s.records
    if not mp.area: return []
    lead = {x.id for l in getattr(s, "objectives", []) if l["status"] == "open" for x in (r.named(l.get("target", "")) if r else [])}
    out = []
    for t in mp.things():
        if t.kind not in VERB or tuple(t.pos) == tuple(mp.pos): continue
        rec = r and r.recs.get(r.keys.get(r.at_key.get((t.area, tuple(t.pos)))))
        g = guess_of(r, rec) if rec else None
        who = label(rec) if rec and rec.names else f"{rec.caption or 'the ' + t.kind} (probably {label(g)})" if g else (rec.caption if rec and rec.caption else f"the {t.kind}")
        edges = [e for e in mp.edges.values() if e.area == t.area and e.dir in DELTA and (e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) == tuple(t.pos)]
        n = sum(sum(e.asked.values()) for e in edges)
        said = (_speech(r, rec) if rec else "") or next((e.said for e in edges if e.said), "")
        if t.kind in ("door", "stairs"):
            to = next((e for e in mp.exits(t.area) if tuple(e.pos) == tuple(t.pos) or (e.pos[0] + DELTA[e.dir][0], e.pos[1] + DELTA[e.dir][1]) == tuple(t.pos)), None)
            tail = f" (leads to: {(mp.region(to.to_area, to.to_pos) or to.to_area) if to else 'not known'})"
        else: tail = f' (checked {n} time{"s" * (n != 1)}; it said "{said[:60]}")' if n else " (not checked yet)"
        steps = _dist(t.pos, mp.pos)
        text = f"{VERB[t.kind]} {who}, {steps} step{'s' * (steps != 1)} {compass(mp.pos, t.pos)}{tail}"
        name = label(rec) if rec and rec.names else label(g) if g else who
        out.append((rec is None or rec.id not in lead, n > 0, steps, (text, name, "guess" if g or t.source == "guess" else "measured", t)))
    return [o[3] for o in sorted(out, key=lambda o: o[:3])[:cap]]


def known(s):
    """'What you know': for each open lead its target through the records and where it was last seen, then the strongest believed links touching the current place or those records. At most LINES."""
    r, out, ids = s.records, [], set()
    if not r: return out
    for l in getattr(s, "objectives", [])[:3]: ids |= {x.id for x in resolve(l, s)[1]}
    cur = r.of_area(s.map.area) if s.map.area else None
    ids |= {cur.id} if cur else set()
    links = sorted((k for k in r.links.values() if r.believed(k) and k["a"] in r.recs and k["b"] in r.recs and label(r.recs[k["a"]]) != k["a"] != label(r.recs[k["b"]]) != k["b"] and (k["a"] in ids or k["b"] in ids) and k["relation"] != "same_look"), key=lambda k: (-(k["source"] != "guess"), -k["n"]))
    for k in links:
        a, b = r.recs[k["a"]], r.recs[k["b"]]
        out.append(f'{label(a)} may be {label(b)} (guess)' if k["relation"] == "same_as" and k["source"] == "guess" else f'{label(a)} {k["relation"]} {label(b)} ({k["source"]})')
    return out[:LINES]


def lead_lines(s):
    """Up to 3 shown leads, instructions before information, newest first within each: 'PROF.OAK: "next door, is looking for you" (not seen yet)' or '(seen: <place>, N steps)' or '(reached)'. The target is not repeated in the quote."""
    out = []
    for l in sorted(reversed(getattr(s, "objectives", [])[:]), key=lambda l: l["sort"] != "instruction" if "sort" in l else 1):
        dest, recs = resolve(l, s)
        q = l["quote"]; t = l.get("target") or ""
        if t and q.lower().startswith(t.lower()): q = q[len(t):].lstrip(" ,:")
        seen = "reached" if l["status"] == "reached" else f"seen: {'here' if dest.area == s.map.area else s.map.areas[dest.area].name or dest.area}, {dest.steps} steps" if dest else "seen before, no known way there" if recs and s.records.where_of(recs[0]) else "not seen yet"
        out.append(f'{t}: "{q[:100]}" ({seen})')
    return out[:3]


def lead_areas(s):
    """The areas where open leads' targets were last seen: untested items there come first."""
    return {d.area for l in getattr(s, "objectives", []) if (d := resolve(l, s)[0])}
