"""The where-line off a menu, read from the linked memory (player/records.py): the place by name or caption, with how sure. No model, no RAM."""


COMPASS = {"UP": "north", "DOWN": "south", "LEFT": "west", "RIGHT": "east"}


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


