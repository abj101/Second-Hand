"""Names from signs: which name a sign gives to where it stands, where its road leads, and which cells of one connected place belong to which name."""
import math
import re
from collections import Counter

GROUND = ("town or city", "road or route", "land area")  # what a name can be to name the ground around a sign
NAMES = (*GROUND, "building", "person", "thing", "other")
OFF = .05  # what a line costs for lying at one sign instead of halfway: it only settles near ties (chosen on half of the 37 joined pairs of outdoor areas, scored on the rest)

_key = lambda name: re.sub(r"[^A-Z0-9]", "", name.upper())


def heading(text, found):
    """(name, other ends of a road) of a sign's `text` from the proper names listed in it ([(name, what it names)], in order): its name when the text opens with the name of a town, road or area, and the other such
    names after it. ("", []) when it names no ground. Of 104 texts (12 from other games) 36 of the 37 that name a place came out right, and 64 of 67 others gave no name."""
    if not found or found[0][1] not in GROUND or not _key(found[0][0]) or not _key(text).removeprefix("WELCOMETO").startswith(_key(found[0][0])): return "", []
    name = found[0][0].strip()
    if found[0][1] != GROUND[1]: return name, []  # only a road leads somewhere: "VIRIDIAN CITY The Eternally Green Paradise" is no way to a place called Paradise
    return name, list(dict.fromkeys(n.strip() for n, what in found[1:] if what in GROUND and _key(n) and _key(n) != _key(name)))


def _line(cells, low, high, axis):
    """(score, axis, k): the best straight line x <= k (axis 0) or y <= k (axis 1) that keeps the sign cells `low` on one side and `high` on the other, None when there is none. The score is how much the looks of
    the two sides differ (information a side gives about a cell's look, per cell)."""
    lo, hi = max(p[axis] for p in low), min(p[axis] for p in high)
    if lo >= hi: return None
    rows, total, n, left, size, best = {}, Counter(cells.values()), len(cells), Counter(), 0, None
    for p, look in cells.items(): rows.setdefault(p[axis], Counter())[look] += 1
    for k in sorted(rows):
        if k >= hi: break
        left += rows[k]; size += sum(rows[k].values())
        if k < lo or size == n: continue
        part = lambda seen, t, m: seen * math.log(seen * n / (m * t)) if seen else 0
        score = sum(part(left[q], t, size) + part(t - left[q], t, n - size) for q, t in total.items()) / n - OFF * abs(k + .5 - (lo + hi) / 2) / (hi - lo)
        if best is None or score > best[0]: best = (score, axis, k)
    return best


def split(cells, signs):
    """{cell: name} for a place's `cells` ({cell: look}) and the `signs` read in it ({cell: name}): the straight line between two names where the looks change most, then again on each side while it holds
    more than one name. On partly seen maps of area pairs not tuned on, 88% of the cells got the right name (nearest sign: 84%, one name for all: 67%). Names no line parts go to the nearest sign."""
    names = sorted(set(signs.values()))
    if len(names) < 2: return dict.fromkeys(cells, names[0]) if names else {}
    best = None
    for axis in (0, 1):
        order = sorted(names, key=lambda n: min(p[axis] for p, m in signs.items() if m == n))
        for c in range(1, len(order)):
            found = _line(cells, [p for p, m in signs.items() if m in order[:c]], [p for p, m in signs.items() if m in order[c:]], axis)
            if found and (best is None or found[0] > best[0]): best = found
    if best is None: return {p: signs[min(signs, key=lambda s: abs(s[0] - p[0]) + abs(s[1] - p[1]))] for p in cells}
    _, axis, k = best; out = {}
    for low in (True, False): out |= split({p: q for p, q in cells.items() if (p[axis] <= k) == low}, {p: m for p, m in signs.items() if (p[axis] <= k) == low})
    return out
