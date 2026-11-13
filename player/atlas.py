"""The atlas: what many runs learned about the same world, derived from their records.

`merge(run, root)` copies one run's record into `root/runs/<run>/`; `rebuild(root)` derives everything else from the seed stores and those records, byte-identical for the same records
(so a run can be left out, merged twice, or thresholds changed, and every tally traces back to runs); `load(root)` is what a warm run needs; `report(run, root)` says what the run taught it.
`python -m player.atlas gate RUN ...` is the offline gate: merge, rebuild twice, score the area matches against the RAM map ids recorded in `truth.jsonl` (the only RAM this module touches).
"""
import json
import os
import re
import shutil
import statistics
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

MIN_CELLS, SHARE, AGREE = 20, .6, .9  # two areas are a cell match when >= 20 and >= 60% of the smaller's cells are stored in the other at one offset and >= 90% of those agree
CLEAR, ANCHOR_AGREE = .8, .8  # only static cells are compared: those whose commonest look has >= 80% of the votes there; the first areas of two boot runs (the same room by construction) need only 80% agreement
STORES = ("looks", "letters", "watchers", "moves")
KEEP = {"trace.jsonl": "trace.jsonl", "memory/texts.jsonl": "texts.jsonl", "memory/map.json": "map.json", "memory/leads.json": "leads.json", "memory/records.json": "records.json", "atlas_uses.jsonl": "atlas_uses.jsonl"}
SEED = {"looks": "looks/pokemon_red.v2.jsonl", "letters": "letters/pokemon_red.v2.jsonl"}
OUTCOME = {"agree": "agreed", "contradict": "contradicted", "interrupted": "interrupted"}


def _rows(path):
    path = Path(path)
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []


def _dump(rows): return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for r in rows)


def _nat(key):
    run, _, local = key.partition(":")
    return run, len(local), local


# ---- records ----
def merge(run, root):
    """Copy the run's record into `root/runs/<run>/` (replacing a record of the same name: merging twice changes nothing), then rebuild. The run folder is only read."""
    from player.letters import Letters
    run, root = Path(run), Path(root); dst = root / "runs" / run.name
    shutil.rmtree(dst, ignore_errors=True); dst.mkdir(parents=True)
    for src, name in KEEP.items():
        if (run / src).exists(): shutil.copy2(run / src, dst / name)
    own = lambda name: [r for r in _rows(run / f"{name}.jsonl") if r.get("run") == run.name]  # the store files start as a copy of the seed: only rows this run wrote are its contribution
    confident = Letters(run / "letters.jsonl").confident()
    dropped = {(r["layout"], json.dumps(r["where"])) for r in own("watchers") if r.get("dropped")}
    rows = {"looks": [r for r in own("looks") if r.get("source") != "guess"],  # a guessed label is not a measurement
            "letters": [r for r in own("letters") if r["glyph"] in confident],  # every vote is a guess; only glyphs that reached confidence in this run count
            "watchers": [r for r in own("watchers") if not r.get("dropped") and (r["layout"], json.dumps(r["where"])) not in dropped and r.get("reads", 5) >= 5],  # run.py logs no read counts yet, so a named, never dropped watcher stands for >= 5 reads; P4b can log `reads`
            "moves": own("moves")}
    for name, r in rows.items(): (dst / f"{name}.jsonl").write_text(_dump(r), encoding="utf-8")
    crops = run / "looks.crops"
    for r in rows["looks"]:
        if (crops / f"{r['look']}.png").exists(): (dst / "looks.crops").mkdir(exist_ok=True); shutil.copy2(crops / f"{r['look']}.png", dst / "looks.crops")
    rebuild(root)


class _Run:
    """One run record, read."""
    def __init__(self, folder):
        folder = Path(folder); self.name = folder.name
        self.doc = json.loads((folder / "map.json").read_text(encoding="utf-8")) if (folder / "map.json").exists() else {"areas": [], "exits": [], "edges": []}
        self.trace, self.texts, self.uses = _rows(folder / "trace.jsonl"), _rows(folder / "texts.jsonl"), _rows(folder / "atlas_uses.jsonl")
        self.areas, self.boot = {}, None
        self.records = json.loads((folder / "records.json").read_text(encoding="utf-8")) if (folder / "records.json").exists() else {"records": [], "links": []}
        boots = any(not a["cells"] for a in self.doc["areas"])  # a run that began at the intro has an area with no cells
        for a in self.doc["areas"]:
            if not a["cells"]: continue  # the intro has no cells: nothing to match or key a fact by
            exits = [(tuple(e["pos"]), e["dir"], e["to_area"], tuple(e["to_pos"])) for e in self.doc["exits"] if e["area"] == a["id"] and e.get("source") != "atlas" and e["to_area"]]
            votes = {(x, y): c for x, y, c in a.get("votes", ())}
            cells = {(x, y): look for x, y, look in a["cells"]}
            clear = lambda p: not votes.get(p) or max(votes[p].values()) >= CLEAR * sum(votes[p].values())
            door = next(((e["area"], tuple(e["pos"]), e["dir"]) for e in self.doc["exits"] if e["to_area"] == a["id"] and e["area"] != a["id"] and e.get("source") != "atlas"), None)  # the exit it hangs from
            self.areas[f"{self.name}:{a['id']}"] = SimpleNamespace(key=f"{self.name}:{a['id']}", run=self.name, id=a["id"], doc=a, exits=exits, name=a.get("name"), door=door,
                                                                   cells=cells, static={p: look for p, look in cells.items() if clear(p)}, regions={n for _, _, n in a["names"]})
        firsts = sorted(int(k.rpartition(":a")[2]) for k in self.areas if re.fullmatch(r"[^:]*:a\d+", k))
        if boots and firsts: self.boot = f"{self.name}:a{firsts[0]}"  # the first area with cells of a boot run: the room it woke up in


# ---- areas across runs ----
def _match(ca, cb, agree_at=AGREE):
    """The offset (cell in b = cell in a + offset) at which the cells of two areas match (section 2), or None."""
    if len(ca) > len(cb): m = _match(cb, ca, agree_at); return m and (-m[0], -m[1])
    if len(ca) < MIN_CELLS: return None
    where = defaultdict(list)
    for q in sorted(cb): where[cb[q]].append(q)
    votes = Counter()
    for p in sorted(ca):
        for q in where.get(ca[p], ()): votes[(q[0] - p[0], q[1] - p[1])] += 1
    best = None
    for off, _ in votes.most_common(5):
        both = [(look, cb[(p[0] + off[0], p[1] + off[1])]) for p, look in ca.items() if (p[0] + off[0], p[1] + off[1]) in cb]
        agree = sum(a == b for a, b in both)
        if len(both) >= SHARE * len(ca) and agree >= agree_at * len(both) and (best is None or agree > best[0]): best = (agree, off)
    return best and best[1]


def _areas(runs):
    """{member key: (atlas id, offset)} and the matched pairs. Two areas of different runs are the same atlas area when their cells match and a name or an exit corroborates it (b: an exit at the same
    cell and direction whose destinations are a cell match too, with the same arrival cell). all pairs, quadratic in areas; index by size or name if atlases get large."""
    nodes = {k: a for r in runs for k, a in r.areas.items()}; keys = sorted(nodes, key=_nat)
    cache = {}
    def cell(ka, kb):
        if (ka, kb) not in cache: cache[ka, kb] = _match(nodes[ka].static, nodes[kb].static)
        return cache[ka, kb]
    def hung(a, b):  # the doors they hang from are one door: their parents match and the door cell is the same under that offset
        (pa, ca, da), (pb, cb, db) = a.door, b.door; ka2, kb2 = f"{a.run}:{pa}", f"{b.run}:{pb}"
        o = cell(ka2, kb2) if ka2 in nodes and kb2 in nodes else None
        return da == db and o is not None and (ca[0] + o[0], ca[1] + o[1]) == cb
    def same(ka, kb):
        off, a, b = cell(ka, kb), nodes[ka], nodes[kb]
        if off is None: return None
        if a.door and b.door and not hung(a, b): return None  # interiors with the same floor plan hang from different doors: two rooms
        if (a.name and a.name == b.name) or a.regions & b.regions: return off
        for pa, da, ta, qa in a.exits:
            for pb, db, tb, qb in b.exits:
                if da != db or (pa[0] + off[0], pa[1] + off[1]) != pb: continue
                ka2, kb2 = f"{a.run}:{ta}", f"{b.run}:{tb}"
                if ka2 in nodes and kb2 in nodes and (o := cell(ka2, kb2)) is not None and (qa[0] + o[0], qa[1] + o[1]) == qb: return off
    accepted = {(ka, kb): off for i, ka in enumerate(keys) for kb in keys[i + 1:] if nodes[ka].run != nodes[kb].run and (off := same(ka, kb)) is not None}
    anchors, failed = sorted((r.boot for r in runs if r.boot in nodes), key=_nat), []
    for kb in anchors[1:]:  # the room every boot run starts in is one atlas area by construction, at the looser agreement; a failure is reported, not forced
        off = accepted.get((anchors[0], kb)) or _match(nodes[anchors[0]].static, nodes[kb].static, ANCHOR_AGREE)
        if off is None: failed.append(kb)
        else: accepted[anchors[0], kb] = off
    moved = True
    while moved:  # fixed point: an exit of an accepted pair that arrives at the same cell of two cell-matching areas accepts those too (a Pokemon Center is the one its town's door leads to)
        moved = False
        for (ka, kb), off in sorted(accepted.items()):
            for pa, da, ta, qa in nodes[ka].exits:
                for pb, db, tb, qb in nodes[kb].exits:
                    ka2, kb2 = f"{nodes[ka].run}:{ta}", f"{nodes[kb].run}:{tb}"
                    if da == db and (pa[0] + off[0], pa[1] + off[1]) == pb and ka2 in nodes and kb2 in nodes and (ka2, kb2) not in accepted and (o := cell(ka2, kb2)) is not None and (qa[0] + o[0], qa[1] + o[1]) == qb:
                        accepted[ka2, kb2] = o; moved = True
    links = defaultdict(list); pairs = []
    for (ka, kb), off in sorted(accepted.items()):
        links[ka].append((kb, off)); links[kb].append((ka, (-off[0], -off[1]))); pairs.append((ka, kb, off))
    member, inconsistent = {}, 0
    for root in keys:  # a component's id is its first member (runs by name), its frame that member's frame
        if root in member: continue
        member[root] = (root, (0, 0)); queue = [root]
        while queue:
            ka = queue.pop(0)
            for kb, off in links[ka]:  # b = a + off, so atlas cell = b cell + (atlas offset of a - off)
                want = (member[ka][1][0] - off[0], member[ka][1][1] - off[1])
                if kb not in member: member[kb] = (root, want); queue.append(kb)
                elif member[kb] != (root, want): inconsistent += 1
    return nodes, member, pairs, inconsistent, {"anchors": anchors, "anchor_failures": failed}


def _share(name, caption):
    """A measured name agrees with a caption when they share a word of four letters or more (plural s ignored). P3's counting-word rule is not merged; swap it in here."""
    words = lambda t: {w.rstrip("s") for w in re.findall(r"[a-z]{4,}", (t or "").lower())}
    return bool(words(name) & words(caption))


def _vote(per_run):
    """{run: value} -> (value, runs measuring it, runs against it, tied). The value is the majority; a tie keeps the first of the tied."""
    by = defaultdict(list)
    for r, v in per_run.items(): by[json.dumps(v, sort_keys=True)].append(r)
    ranked = sorted(by.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    return json.loads(ranked[0][0]), sorted(ranked[0][1]), sorted(r for _, rs in ranked[1:] for r in rs), len(ranked) > 1 and len(ranked[1][1]) == len(ranked[0][1])


def _fid(kind, key):
    if kind in ("exit", "said"): return f"{kind}:{key[0]}:{key[1][0]},{key[1][1]}:{key[2]}"
    if kind in ("name", "caption"): return f"{kind}:{key}"
    if kind == "option": return "option:" + json.dumps(key, separators=(",", ":"))
    return f"first:{key[0]}:{key[1]}"


def _parse(fid):
    kind, _, rest = fid.partition(":")
    if kind in ("exit", "said"): area, cell, d = rest.rsplit(":", 2); x, y = cell.split(","); return kind, (area, (int(x), int(y)), d)
    if kind == "option": return kind, json.loads(rest)
    if kind == "first": return kind, tuple(rest.split(":", 1))
    return kind, rest


def _remap(kind, key, member):
    """The same key in today's atlas ids and frames, or None when its area is gone."""
    def at(area, cell=None):
        if area not in member: return None
        aid, off = member[area]; return aid if cell is None else (aid, (cell[0] + off[0], cell[1] + off[1]))
    if kind in ("exit", "said"): a = at(key[0], key[1]); return a and (a[0], a[1], key[2])
    if kind in ("name", "caption"): return at(key)
    if kind == "option" and key[0] == "edge": a = at(key[1], key[2]); return a and ["edge", a[0], list(a[1]), key[3]]
    if kind == "option" and key[0] == "thing": a = at(key[1], key[2]); return a and ["thing", a[0], list(a[1])]
    if kind == "first" and key[0] == "area": a = at(key[1]); return a and ("area", a)
    return key


# ---- one run's derived events and option outcomes ----
def _target(t, run, member):
    """A trace choice's target in atlas terms: an edge, a thing or a menu row."""
    def at(area, cell):
        if f"{run}:{area}" not in member: return None
        aid, off = member[f"{run}:{area}"]; return aid, [cell[0] + off[0], cell[1] + off[1]]
    if not t: return None
    if len(t) == 3 and isinstance(t[1], list): a = at(t[0], t[1]); return a and ["edge", a[0], a[1], t[2]]
    if len(t) == 2 and isinstance(t[1], list): a = at(t[0], t[1]); return a and ["thing", a[0], a[1]]
    return ["row", t[0], t[1]] if len(t) == 2 else None


def _derive(run, member):
    """(events, options) from the trace, texts and map of one run (section 1): events [{n, kind, what, place, target, step}], options [(target, bucket)]."""
    rows, texts = run.trace, defaultdict(list)
    for t in run.texts: texts[t["step"]].append(t["text"])
    plc = lambda local: member.get(f"{run.name}:{local}", (None,))[0]
    seen_places, seen_layouts, seen_texts, events, bucket = set(), set(), set(), [], {}  # bucket: step -> (target, new | same | nothing)
    for i, row in enumerate(rows):
        prev = rows[i - 1] if i else None
        tg = lambda r: _target(r["choice"]["target"], run.name, member) if r and r.get("choice") else None
        cause = {"place": plc(prev["place"]) if prev else None, "target": tg(prev), "step": prev["step"] if prev else row["step"]}
        fresh = []  # things first seen on this row's screen: the previous choice brought them
        if (here := plc(row["place"])) and here not in seen_places: seen_places.add(here); fresh.append(("area", here))
        t = row["choice"]["target"] if row.get("choice") else None
        if t and len(t) == 2 and isinstance(t[1], str) and t[0] not in seen_layouts: seen_layouts.add(t[0]); fresh.append(("layout", t[0]))
        for kind, what in fresh: events.append({"n": len(events), "kind": kind, "what": what, **cause})
        new_text = any(x not in seen_texts for x in texts.get(row["step"], ())); seen_texts.update(texts.get(row["step"], ()))
        if tg(row) is not None: bucket[row["step"]] = (tg(row), "new" if new_text else "nothing" if "no_change" in row["outcome"]["effects"] else "same")
        if fresh and tg(prev) is not None: bucket[prev["step"]] = (tg(prev), "new")
    return events, [bucket[s] for s in sorted(bucket)]


# ---- records across runs (M3) ----
def _records(runs, member):
    """{"records", "links"} of every run, tagged with the runs that measured them and remapped to atlas areas and frames. Places are one record per atlas area; a person or object is one record per
    name (else per first look and area). Links come out as guesses: n = runs that counted it for, against = runs that counted it against. A run's records loaded from the atlas (ids P:/O:) are not its own."""
    from player.review import _letters
    recs, links = {}, defaultdict(lambda: {"for": set(), "against": set()})
    for r in runs:
        at = lambda local, cell=None: member.get(f"{r.name}:{local}") and (member[f"{r.name}:{local}"][0], *(((cell[0] + member[f"{r.name}:{local}"][1][0], cell[1] + member[f"{r.name}:{local}"][1][1]),) if cell else ()))
        own, ids = [x for x in r.records["records"] if x["id"][:2] not in ("P:", "O:")], {}
        for x in own:
            name = max(x["names"], key=lambda n: sum(x["names"][n].values()), default=None)
            if x["kind"] == "place":
                a = at(x["area"]) if x["area"] else None
                if a: ids[x["id"]] = "P:" + a[0]
            else:
                spot = _loc(max(x["where"], key=x["where"].get)) if x["where"] else None; a = spot and at(spot[0])
                key = f"N:{_letters(name)}" if name and _letters(name) else f"L:{x['kind']}:{x['looks'][0] if x['looks'] else ''}:{a[0] if a else ''}"
                ids[x["id"]] = "O:" + key
        for x in own:
            if x["id"] not in ids: continue
            t = recs.setdefault(ids[x["id"]], {"id": ids[x["id"]], "kind": x["kind"], "names": {}, "looks": [], "caption": Counter(), "where": Counter(), "door": Counter(), "area": ids[x["id"]][2:] if x["kind"] == "place" else None, "runs": set()})
            t["runs"].add(r.name); t["caption"][x["caption"]] += bool(x["caption"])
            for n, srcs in x["names"].items():
                for src, c in srcs.items(): t["names"].setdefault(n, {}).setdefault(src, 0); t["names"][n][src] += c
            t["looks"] += [l for l in x["looks"] if l not in t["looks"]]
            for k, c in x["where"].items():
                a2 = _loc(k); m = at(a2[0], a2[1])
                if m: t["where"][f"{m[0]}|{m[1][0]}|{m[1][1]}"] += c
            if x["door"]:
                m = at(x["door"][0], tuple(x["door"][1:3]))
                if m: t["door"][json.dumps([m[0], *m[1], x["door"][3]])] += 1
        for l in r.records["links"]:
            a, b = ids.get(l["a"], l["a"] if l["a"][:2] in ("P:", "O:") else None), ids.get(l["b"], l["b"] if l["b"][:2] in ("P:", "O:") or l["b"].startswith("text:") else None)
            if a and b: links[a, l["relation"], b]["for" if l["n"] > l["against"] else "against"].add(r.name)
    pick = lambda c: sorted(c.items(), key=lambda kv: (-kv[1], str(kv[0])))[0][0] if c else None
    out = [{"id": t["id"], "kind": t["kind"], "names": dict(sorted(t["names"].items())), "looks": t["looks"], "caption": pick(t["caption"]), "where": dict(sorted(t["where"].items())),
            "door": json.loads(pick(t["door"])) if t["door"] else None, "area": t["area"], "against": {}, "last": 0, "confirmed": -10 ** 6, "runs": sorted(t["runs"])} for _, t in sorted(recs.items())]
    have = {t["id"] for t in out}
    return {"records": out, "links": [{"a": a, "relation": rel, "b": b, "source": "guess", "n": len(v["for"]), "against": len(v["against"]), "last": 0, "runs": sorted(v["for"] | v["against"])}
                                      for (a, rel, b), v in sorted(links.items()) if a in have and (b in have or b.startswith("text:"))]}


def _loc(key): a, x, y = key.split("|"); return a, (int(x), int(y))


# ---- the build ----
def _build(root, skip=()):
    """Everything derived from the records in `root/runs` except those named in `skip`: SimpleNamespace(areas, facts, storyline, summary, member)."""
    runs = [_Run(d) for d in sorted((Path(root) / "runs").glob("*")) if d.is_dir() and d.name not in skip]
    nodes, member, pairs, inconsistent, anchoring = _areas(runs)
    by_root = defaultdict(list)
    for k in sorted(nodes, key=_nat): by_root[member[k][0]].append(k)
    areas = []
    for aid, ks in by_root.items():
        votes, walked, names = defaultdict(Counter), set(), {}
        for k in ks:
            off = member[k][1]; a = nodes[k]; mv = lambda p: (p[0] + off[0], p[1] + off[1])
            for p, look in a.cells.items(): votes[mv(p)][look] += 1
            walked |= {mv(tuple(w)) for w in a.doc["walked"]}
            for x, y, n in a.doc["names"]: names.setdefault(mv((x, y)), n)
        top = lambda items: Counter(i for i in items if i).most_common(1) and sorted(Counter(i for i in items if i).items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        areas.append({"id": aid, "name": top([nodes[k].name for k in ks]), "caption": top([nodes[k].doc.get("caption") for k in ks]), "members": [[k, list(member[k][1])] for k in ks],
                      "cells": [[x, y, sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]] for (x, y), c in sorted(votes.items())], "walked": [list(w) for w in sorted(walked)],
                      "names": [[x, y, n] for (x, y), n in sorted(names.items())], "votes": [[x, y, dict(sorted(c.items()))] for (x, y), c in sorted(votes.items())]})
    facts, who = {}, defaultdict(lambda: defaultdict(set))
    def add(kind, key, value, source, runs_, against=(), tied=False, **extra):
        fid = _fid(kind, key); facts[fid] = {"id": fid, "kind": kind, "key": key, "value": value, "source": source, "runs": runs_, "used": 0, "agreed": 0, "contradicted": 0, "interrupted": 0, "presses": {},
                                              "status": "active", "last": None, "tied": tied, **extra}
        who[fid]["contradicted"].update(against)
    conflicts = []
    def voted(kind, key, per_run, source="measured", **extra):
        value, ok, against, tied = _vote(per_run)
        add(kind, key, value, source, ok, against, tied, **extra)
        if against or tied: conflicts.append({"id": _fid(kind, key), "values": {json.dumps(v, sort_keys=True): sorted(r for r, x in per_run.items() if x == v) for v in per_run.values()}, "tied": tied})
    ex, nm, said, cap = defaultdict(dict), defaultdict(dict), defaultdict(dict), defaultdict(dict)
    opt, first = defaultdict(lambda: {"runs": set(), "n": Counter()}), defaultdict(lambda: {"runs": {}, "cause": Counter()})
    for r in runs:
        at = lambda local, cell=None: (member[f"{r.name}:{local}"][0], (cell[0] + member[f"{r.name}:{local}"][1][0], cell[1] + member[f"{r.name}:{local}"][1][1])) if cell else member[f"{r.name}:{local}"][0]
        have = lambda local: f"{r.name}:{local}" in member
        for e in r.doc["exits"]:
            if e.get("source") != "atlas" and have(e["area"]) and have(e["to_area"]) and e["to_area"]:
                a, d = at(e["area"], e["pos"]), at(e["to_area"], e["to_pos"]); ex[a[0], a[1], e["dir"]][r.name] = [d[0], list(d[1])]
        for e in r.doc["edges"]:
            if e.get("source") != "atlas" and e.get("said") and have(e["area"]): a = at(e["area"], e["pos"]); said[a[0], a[1], e["dir"]][r.name] = e["said"]
        for k, a in r.areas.items():
            if a.name: nm[member[k][0]][r.name] = a.name
            if a.doc.get("caption"): cap[member[k][0]][r.name] = a.doc["caption"]
        events, options = _derive(r, member)
        for tg, bucket in options: opt[json.dumps(tg)]["runs"].add(r.name); opt[json.dumps(tg)]["n"][bucket] += 1
        for ev in events:
            f = first[ev["kind"], ev["what"]]; f["runs"].setdefault(r.name, ev["n"]); f["cause"][json.dumps([ev["place"], ev["target"]])] += 1
    for (a, c, d), per in sorted(ex.items()): voted("exit", (a, c, d), per)
    for a, per in sorted(nm.items()): voted("name", a, per)
    for (a, c, d), per in sorted(said.items()):
        texts = Counter(per.values()); add("said", (a, c, d), dict(sorted(texts.items())), "measured", sorted(per))
    for a, per in sorted(cap.items()):
        value, ok, against, tied = _vote(per)
        add("caption", a, value, "guess", ok)
        for run, name in sorted(nm.get(a, {}).items()):
            if run not in ok: who[_fid("caption", a)]["agreed" if _share(name, value) else "contradicted"].add(run)
    for t, o in sorted(opt.items()): add("option", json.loads(t), dict(sorted(o["n"].items())), "measured", sorted(o["runs"]))
    for (kind, what), f in sorted(first.items()):
        place, target = json.loads(sorted(f["cause"].items(), key=lambda kv: (-kv[1], kv[0]))[0][0])
        add("first", (kind, what), {"place": place, "target": target}, "measured", sorted(f["runs"]), order=statistics.median(f["runs"].values()))
    dropped = 0
    for r in runs:  # uses: a run's logged reliance on facts it loaded, resolved to today's ids (section 2)
        for u in r.uses:
            kind, key = _parse(u["fact"]); key = _remap(kind, key, member); fid = key is not None and _fid(kind, key)
            if not fid or fid not in facts: dropped += 1; continue
            s = who[fid]; s["used"].add(r.name); s[OUTCOME[u["outcome"]]].add(r.name)
            facts[fid]["presses"][u["outcome"]] = facts[fid]["presses"].get(u["outcome"], 0) + 1; facts[fid]["last"] = r.name
    for fid, f in facts.items():
        s = who[fid]
        for k in ("used", "agreed", "contradicted", "interrupted"): f[k] = len(s[k])
        support = len(f["runs"]) + f["agreed"] - 1
        if f["source"] == "guess" and f["agreed"] >= 2 and f["contradicted"] == 0: f["source"] = "measured"  # promoted
        if f["source"] == "measured" and not f["tied"] and f["contradicted"] >= 2 and f["contradicted"] > support: f["status"] = "demoted"  # restored again as soon as the support outweighs it
    exits = [f for f in facts.values() if f["kind"] == "exit" and f["status"] == "active" and not f["tied"] and f["source"] == "measured"]
    doc = {"areas": areas, "exits": [{"area": f["key"][0], "pos": list(f["key"][1]), "dir": f["key"][2], "to_area": f["value"][0], "to_pos": f["value"][1], "n": len(f["runs"])} for f in exits],
           "edges": [], "things": [], "left": {}, "current": {"area": None, "pos": [0, 0]}}
    story = sorted((f for f in facts.values() if f["kind"] == "first"), key=lambda f: (f["order"], f["id"]))
    summary = {"runs": [r.name for r in runs], "areas": len(areas), "matched_pairs": len(pairs), "inconsistent_offsets": inconsistent, **anchoring, "conflicts": conflicts, "dropped_uses": dropped,
               "facts": dict(sorted(Counter(f["kind"] for f in facts.values()).items())), "demoted": sorted(f["id"] for f in facts.values() if f["status"] == "demoted")}
    return SimpleNamespace(runs=[r.name for r in runs], areas=areas, facts=facts, records={**_records(runs, member), "keys": {}}, doc=doc, storyline=story, summary=summary, member=member, pairs=pairs)


def rebuild(root, seed=None, skip=()):
    """Write the derived files in `root`: map.json (atlas ids), facts.jsonl, summary.json, and the row stores (the seed's rows then each run's). `seed`: the folder holding looks/ and letters/ (default AVATAR_RUNS).
    `skip`: runs to leave out (their records stay). The same records give the same bytes."""
    root, seed = Path(root), Path(seed or os.environ.get("AVATAR_RUNS", "runs")); b = _build(root, skip)
    (root / "map.json").write_text(json.dumps(b.doc, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    (root / "records.json").write_text(json.dumps(b.records, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    (root / "facts.jsonl").write_text(_dump(sorted(b.facts.values(), key=lambda f: f["id"])), encoding="utf-8")
    (root / "summary.json").write_text(json.dumps(b.summary, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8")
    for name in STORES:
        lines = [l for src in ([seed / SEED[name]] if name in SEED else []) + [root / "runs" / r / f"{name}.jsonl" for r in b.runs] if src.exists() for l in src.read_text(encoding="utf-8").splitlines(keepends=True)]
        (root / f"{name}.jsonl").write_text("".join(l if l.endswith("\n") else l + "\n" for l in lines), encoding="utf-8")
    crops = root / "looks.crops"; shutil.rmtree(crops, ignore_errors=True)
    for src in ([seed / "looks/pokemon_red.v2.crops"] if (seed / "looks/pokemon_red.v2.crops").exists() else []) + [root / "runs" / r / "looks.crops" for r in b.runs]:
        for png in sorted(src.glob("*.png")) if src.exists() else ():
            crops.mkdir(exist_ok=True)
            if not (crops / png.name).exists(): shutil.copy2(png, crops / png.name)
    return b


def load(root):
    """What a warm run needs: `map` (the folder for Map.load(mode='atlas')), the active `facts` by id, the `story` (first-time facts in order: seen in >= 2 runs, all while there are fewer than 2 runs; layouts never) `records` (records.json: run-tagged records and guess links for Records(atlas=)) and the row store paths."""
    root = Path(root); rows = _rows(root / "facts.jsonl"); n = len(json.loads((root / "summary.json").read_text(encoding="utf-8"))["runs"]) if (root / "summary.json").exists() else 0
    facts = {f["id"]: f for f in rows if f["status"] == "active"}
    story = sorted((f for f in facts.values() if f["kind"] == "first" and f["key"][0] != "layout" and (n < 2 or len(f["runs"]) >= 2)), key=lambda f: (f["order"], f["id"]))
    return SimpleNamespace(map=root, facts=facts, story=story, records=root / "records.json", **{name: root / f"{name}.jsonl" for name in STORES})


def report(run, root, rungs=None):
    """Write `<run>/atlas_report.json` and `.md` (section 8) for a run already merged into `root`: what it loaded, used, agreed with, contradicted, taught and broke. `rungs`: the ladder rungs, passed in."""
    run, root = Path(run), Path(root)
    before, after = _build(root, skip=(run.name,)), _build(root)
    hit = defaultdict(Counter)
    for u in _rows(run / "atlas_uses.jsonl"):
        kind, key = _parse(u["fact"]); key = _remap(kind, key, after.member); fid = key is not None and _fid(kind, key)
        if fid in after.facts: hit[fid][u["outcome"]] += 1
    f0, f1 = before.facts, after.facts
    out = {"run": run.name, "rungs": rungs, "loaded": dict(sorted(Counter(f["kind"] for f in f0.values() if f["status"] == "active").items())),
           "used": len(hit), "agreed": sum(1 for c in hit.values() if c["agree"]), "contradicted": sum(1 for c in hit.values() if c["contradict"]), "interrupted": sum(1 for c in hit.values() if c["interrupted"]),
           "demoted": sorted(i for i, f in f1.items() if f["status"] == "demoted" and f0.get(i, {}).get("status") != "demoted"),
           "restored": sorted(i for i, f in f1.items() if f["status"] == "active" and f0.get(i, {}).get("status") == "demoted"),
           "promoted": sorted(i for i, f in f1.items() if f["source"] == "measured" and f0.get(i, {}).get("source") == "guess"),
           "new_facts": sorted(i for i in f1 if i not in f0), "failures": sorted(i for i, c in hit.items() if c["contradict"]),
           "conflicts": after.summary["conflicts"], "dropped_uses": after.summary["dropped_uses"],
           "top_agreed": [[f["id"], f["agreed"]] for f in sorted(f1.values(), key=lambda f: (-f["agreed"], f["id"]))[:5] if f["agreed"]],
           "demotions": [{k: f1[i][k] for k in ("id", "runs", "agreed", "contradicted", "interrupted", "value")} for i in after.summary["demoted"]]}
    (run / "atlas_report.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    lines = [f"# Atlas report: {run.name}", "", f"- loaded: {out['loaded']}", f"- used {out['used']}, agreed {out['agreed']}, contradicted {out['contradicted']}, interrupted {out['interrupted']}",
             f"- demoted {len(out['demoted'])}, restored {len(out['restored'])}, promoted {len(out['promoted'])}; new facts {len(out['new_facts'])}; failures recorded {len(out['failures'])}",
             f"- rungs: {rungs}", f"- measurement conflicts: {len(out['conflicts'])}; dropped uses: {out['dropped_uses']}", "", "## Top facts by agreed runs", *[f"- {i}: {n}" for i, n in out["top_agreed"]],
             "", "## Demotions", *[f"- {d['id']}: measured by {len(d['runs'])}, agreed {d['agreed']}, contradicted {d['contradicted']}" for d in out["demotions"]]]
    (run / "atlas_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


# ---- the offline gate: scoring against the RAM map ids in truth.jsonl (python -m player.atlas gate RUN ...) ----
def score(root, runs_dir):
    """Matched member pairs of different runs against the RAM map ids of the steps spent in them. Precision: the share of those steps whose RAM map (outdoor maps that join without a cut counted as one)
    is the pair's majority one. Recall (reported): atlas areas per RAM map id, duplicates listed. Steps are the trace's: its `place` is a local area id, or a region name found in that run's map."""
    from player.map import JOINED
    root, runs_dir = Path(root), Path(runs_dir); b = _build(root)
    steps = {}  # member key -> [RAM map class per step]
    for name in b.runs:
        truth = {r["step"]: r["map"] for r in _rows(runs_dir / name / "truth.jsonl")}
        doc = json.loads((root / "runs" / name / "map.json").read_text(encoding="utf-8")); regions = {n: a["id"] for a in doc["areas"] for _, _, n in a["names"]}
        for r in _rows(root / "runs" / name / "trace.jsonl"):
            local = r["place"] if f"{name}:{r['place']}" in b.member else regions.get(r["place"])
            if local and r["step"] - 1 in truth: steps.setdefault(f"{name}:{local}", []).append(0 if truth[r["step"] - 1] in JOINED else truth[r["step"] - 1])  # a trace row is written before its press: its place is where truth ended the step before
    agree = total = 0; bad, pairs_ = [], 0
    for aid in sorted({a for a, _ in b.member.values()}):
        ks = [k for k, (a, _) in sorted(b.member.items(), key=lambda kv: _nat(kv[0])) if a == aid and k in steps]
        for i, ka in enumerate(ks):
            for kb in ks[i + 1:]:
                if ka.partition(":")[0] == kb.partition(":")[0]: continue
                both = steps[ka] + steps[kb]; maj, n = Counter(both).most_common(1)[0]; pairs_ += 1; agree += n; total += len(both)
                if n / len(both) < .95: bad.append({"pair": [ka, kb], "agree": round(n / len(both), 4), "maps": dict(Counter(both))})
    per_map = defaultdict(set)
    for k, cls in steps.items(): per_map[Counter(cls).most_common(1)[0][0]].add(b.member[k][0])
    return {"runs": b.runs, "atlas_areas": len(b.areas), "matched_pairs": pairs_, "cell_matches": len(b.pairs), "steps": total, "precision": round(agree / total, 4) if total else None, "pairs_below_95": bad,
            "areas_per_ram_map": {str(m): len(a) for m, a in sorted(per_map.items())}, "duplicates": {str(m): sorted(a) for m, a in sorted(per_map.items()) if len(a) > 1},
            "facts": b.summary["facts"], "conflicts": len(b.summary["conflicts"]), "inconsistent_offsets": b.summary["inconsistent_offsets"],
            "storyline_areas": [[f["key"][1], f["value"], len(f["runs"])] for f in b.storyline if f["key"][0] == "area"]}


def main(argv):
    if argv[:1] != ["gate"]: sys.exit("usage: python -m player.atlas gate RUN ... [--out FILE]")
    runs_dir = Path(os.environ.get("AVATAR_RUNS", "runs")); out = Path(argv[argv.index("--out") + 1]) if "--out" in argv else Path(".tmp/v3/p4a/atlas.json")
    names = [Path(a).name for a in argv[1:] if not a.startswith("-") and Path(a) != out]  # run names or run folders
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "atlas"
        for n in names: merge(runs_dir / n, root)
        first = {p.name: p.read_bytes() for p in sorted(root.glob("*.json*"))}
        rebuild(root); second = {p.name: p.read_bytes() for p in sorted(root.glob("*.json*"))}
        result = {**score(root, runs_dir), "deterministic": first == second, "files": sorted(first)}
    out.parent.mkdir(parents=True, exist_ok=True); out.write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("pairs_below_95", "storyline_areas")}, indent=1))


if __name__ == "__main__": main(sys.argv[1:])
