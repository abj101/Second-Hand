"""Offline gate for fix packet X on a finished run, no model calls and nothing written to the run: stored texts cleaned, cached reviewer replies replayed through the real propose/add/learn,
the journal re-read under the story rule, and the real decider cards re-rendered with the new head.  usage: python scripts/fixm_offline.py runs/v3_ladder_m_s1  ->  .tmp/v3/fixm/offline.json"""
import json
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from player import card, review
from player.act import clean
from player.journal import Journal
from player.records import JOIN, RECENT, Records
from player.review import Reviewer, propose
import importlib.util

_spec = importlib.util.spec_from_file_location("screens", Path(__file__).resolve().parents[1] / "tests/player/screens.py")  # a stray site-packages `tests` hides the namespace package
screens = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(screens); sensed = screens.sensed

run = Path(sys.argv[1]); rows = lambda p: [json.loads(l) for l in (run / p).read_text(encoding="utf-8").splitlines() if l.strip()]
texts, calls, journal = rows("memory/texts.jsonl"), rows("calls.jsonl"), rows("memory/journal.jsonl")
old = json.loads((run / "memory/records.json").read_text(encoding="utf-8"))["records"]
out = {}

# 1. no stored text holds a frame '?' run once cleaned
cleaned = [(t["step"], clean(t["text"])) for t in texts]
out["frame_runs"] = sum(bool(re.search(r"(^|\n)\?|\?($|\n)|\?\s\?", c)) for _, c in cleaned)
out["texts_kept"] = sum(bool(c) for _, c in cleaned), len(cleaned)

# 2. person records at step 99: the stored sightings joined under the new rule (same area, last seen within RECENT decisions, a sighting within JOIN cells); a stored estimate, not a replay of sight
people = sorted((r for r in old if r["kind"] == "person"), key=lambda r: r["last"]); groups = []
cells = lambda r: [(k.split("|")[0], int(k.split("|")[1]), int(k.split("|")[2])) for k in r["where"]]
for r in people:
    g = next((g for g in groups if any(r["last"] - m["last"] <= RECENT and a == b and abs(x - u) + abs(y - v) <= JOIN for m in g for a, x, y in cells(r) for b, u, v in cells(m)) ), None)
    if g is None: groups.append([r])
    else: g.append(r)
out["person_records_before"], out["person_records_after_join"] = len(people), len(groups)

# 3. cached reviewer replies replayed on clean texts through propose, Reviewer.add and Records.learn
tmp = Path(tempfile.mkdtemp()); s = sensed(tmp); s.map = SimpleNamespace(edges={}, area=None, region=lambda *a: None); s.text_places = []
rv = Reviewer(tmp, "r"); rv.records = Records(tmp / "memory", s.looks)
for r in old:  # people and places named by the run's own signs stay
    if r["kind"] == "place" and r["names"]: rv.records.name(rv.records.new("place", 0, area=r["area"]), next(iter(r["names"])), "sign")
unq = lambda q: re.sub(r"\s*\?[\s?]*", " ", q).strip()  # the model would copy a clean text, not the frame
shown = {}
reviews = {c["step"]: c for c in calls if c["role"] == "review" and c["user"].startswith("New game text")}
for n in sorted(reviews):
    s.step, s.texts = n, [c for st, c in cleaned if st <= n and c]
    fresh = [c for st, c in cleaned if st == n and c]
    data = reviews[n]["response"]; data = json.loads(data) if isinstance(data, str) else dict(data)
    for k in ("new",): data[k] = [{**x, "quote": unq(x.get("quote", "")), "target": unq(x.get("target", ""))} for x in data.get(k) or []]
    for f in data.get("facts") or []: f["quote"] = unq(f.get("quote", ""))
    extra = {}
    model = SimpleNamespace(call=None); import player.review as R
    R._ask = lambda *a, _d=data, **k: _d
    for p in propose(model, s.texts, fresh or s.texts[-2:], rv.leads, [], None, (), extra): rv.add(s, p)
    rv.records.learn(s, extra)
    if extra.get("goal"): rv.goal = extra["goal"]
    shown[n] = [l["id"] for l in rv.live()]
    rv.update(SimpleNamespace(**{**s.__dict__, "map": SimpleNamespace(edges={}, area=None, region=lambda *a: None)}, readings=[], reread=[])) if False else None
names = [n for r in rv.records.recs.values() if r.kind != "place" for n in r.names]
out["names"] = names
out["bad_names"] = [n for n in names if len(re.sub(r"[^A-Za-z]", "", n)) < 3 or n != n.upper()]
out["lead_ids_shown_by_review_step"] = shown
out["leads_total"], out["leads_shown_at_end"] = len(rv.leads), [(l["id"], l["target"]) for l in rv.live()]

# 4. dry under the story rule: stored 'new' without ground
story = lambda x: not re.match(r"\d+ new cells$", x) and x != "new record or link"
dry, reach = 0, []
for e in journal:
    dry = 0 if [x for x in e.get("new", []) if story(x)] else dry + 1
    if dry == 12: reach.append(e["n"])
out["dry_reaches_12_at"] = reach; out["dry_in_67_93"] = any(67 <= n <= 93 for n in reach)

# 5. the real decider cards at steps 66 and 83 re-rendered with the new head: lead lines present, under the cap
decide = {c["step"]: c["user"] for c in calls if c["role"] == "decide"}
out["cards"] = {}
for n in (66, 83):
    j = Journal(tmp / f"j{n}.jsonl"); j.entries = [{**e, "new": [x for x in e.get("new", []) if story(x)], "cells": 0} for e in journal if e["n"] <= n]
    s2 = sensed(tmp / f"s{n}"); s2.journal, s2.records, s2.texts = j, rv.records, [c for st, c in cleaned if st <= n and c]
    s2.objectives, s2.story, s2.step = [l for l in rv.live() if l["step"] <= n], rv.goal, n
    tail = decide.get(n, "").split("Options:\n")[-1].splitlines()
    opts = [card.Option(i, "place", re.sub(r"^\d+\. ", "", t), None, "measured") for i, t in enumerate(tail, 1) if re.match(r"\d+\. ", t)]
    text = card.card(s2, opts)
    out["cards"][n] = {"chars": len(text), "under_cap": len(text) <= card.CARD_CAP, "oak_line": "PROF.OAK" in text and bool(re.search(r'PROF\.OAK: "', text)), "head": text.split("Options:")[0]}
out["pass"] = (out["frame_runs"] == 0 and out["person_records_after_join"] <= 8 and not out["bad_names"] and out["dry_in_67_93"] and all(c["under_cap"] and c["oak_line"] for c in out["cards"].values()))
Path(".tmp/v3/fixm").mkdir(parents=True, exist_ok=True); Path(".tmp/v3/fixm/offline.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(json.dumps({k: v for k, v in out.items() if k != "cards"}, ensure_ascii=False, indent=1)); print({n: {k: v for k, v in c.items() if k != "head"} for n, c in out["cards"].items()})
