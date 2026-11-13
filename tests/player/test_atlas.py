"""The atlas: run records in, a deterministic merged map, tallied facts and a storyline out. Runs here are synthetic folders (no emulator, no model)."""
import json

import pytest

from player import atlas
from player.map import Map
from player.senses import COLS, PLAYER, ROWS, View


@pytest.fixture(autouse=True)
def seed(tmp_path, monkeypatch):
    (tmp_path / "seed").mkdir(); monkeypatch.setenv("AVATAR_RUNS", str(tmp_path / "seed"))  # never the real stores


def room(tag, dx=0, dy=0, w=6, h=6): return [[x + dx, y + dy, f"{tag}{x},{y}"] for x in range(w) for y in range(h)]


def area(ident, cells, name=None, caption=None, names=()):
    return {"id": ident, "name": name, "cells": cells, "walked": [c[:2] for c in cells[:3]], "blocked": [], "names": [[*c, n] for c, n in names], "caption": caption, "votes": []}


def make_run(tmp, name, areas, exits=(), edges=(), trace=(), texts=(), uses=(), **files):
    """A run folder as `merge` reads it. exits: (area, cell, dir, to area, to cell)."""
    run = tmp / "runs" / name; (run / "memory").mkdir(parents=True, exist_ok=True)
    doc = {"areas": areas, "exits": [{"area": a, "pos": list(p), "dir": d, "to_area": t, "to_pos": list(q), "step": 1, "source": "measured", "n": 1, "tries": 1} for a, p, d, t, q in exits],
           "edges": list(edges), "things": [], "left": {}, "current": {"area": None, "pos": [0, 0]}}
    (run / "memory" / "map.json").write_text(json.dumps(doc), encoding="utf-8")
    (run / "trace.jsonl").write_text("".join(json.dumps(r) + "\n" for r in trace), encoding="utf-8")
    (run / "memory" / "texts.jsonl").write_text("".join(json.dumps(r) + "\n" for r in texts), encoding="utf-8")
    if uses: (run / "atlas_uses.jsonl").write_text("".join(json.dumps(r) + "\n" for r in uses), encoding="utf-8")
    for fname, rows in files.items(): (run / fname).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return run


def world(tmp, name, *, exit=True, dx=0, dy=0, uses=(), names=(None, None), caption=None, **kw):
    """Two rooms T (a1) and U (a2); the stairs at (2, 2) of T lead to (1, 1) of U. The whole world shifted by (dx, dy) in this run's frame."""
    ex = [("a1", (2 + dx, 2 + dy), "UP", "a2", (1, 1))] if exit else []
    return make_run(tmp, name, [area("a1", room("T", dx, dy), names[0], caption), area("a2", room("U"), names[1])], ex, uses=uses, **kw)


def use(fact, outcome, step=1): return {"fact": fact, "step": step, "outcome": outcome, "evidence": ""}


def facts(root): return {f["id"]: f for f in map(json.loads, (root / "facts.jsonl").read_text(encoding="utf-8").splitlines())}


def tree(root): return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file() and "runs" not in p.relative_to(root).parts}


STAIRS = "exit:r1:a1:2,2:UP"


# ---- areas across runs ----
def test_same_floor_looks_with_no_shared_exit_or_name_stay_separate(tmp_path):
    root = tmp_path / "atlas"
    for n in ("r1", "r2"): atlas.merge(world(tmp_path, n, exit=False), root)
    assert len(json.loads((root / "map.json").read_text())["areas"]) == 4


def test_a_shared_exit_matches_the_rooms_at_the_right_offset(tmp_path):
    root = tmp_path / "atlas"
    atlas.merge(world(tmp_path, "r1"), root); atlas.merge(world(tmp_path, "r2", dx=3, dy=2), root)
    areas = {a["id"]: a for a in json.loads((root / "map.json").read_text())["areas"]}
    assert set(areas) == {"r1:a1", "r1:a2"}
    assert dict(areas["r1:a1"]["members"]) == {"r1:a1": [0, 0], "r2:a1": [-3, -2]}  # r2's cell (x, y) is the atlas's (x - 3, y - 2)
    assert facts(root)[STAIRS]["runs"] == ["r1", "r2"]  # one fact: the two runs' exits are the same exit


def test_a_name_also_matches_and_one_runs_split_areas_both_join_one_atlas_area(tmp_path):
    root = tmp_path / "atlas"
    big = [[x, y, f"F{x},{y}"] for x in range(8) for y in range(4)]
    make_run(tmp_path, "r1", [area("a1", big, "HALL")])
    make_run(tmp_path, "r2", [area("a1", [c for c in big if c[0] < 5], "HALL"), area("a2", [[x - 3, y, look] for x, y, look in big if x >= 3], "HALL")])  # a2's frame starts at x = 3
    for n in ("r1", "r2"): atlas.merge(tmp_path / "runs" / n, root)
    (a,) = json.loads((root / "map.json").read_text())["areas"]
    assert dict(a["members"]) == {"r1:a1": [0, 0], "r2:a1": [0, 0], "r2:a2": [3, 0]}


# ---- rebuild ----
def test_rebuild_is_deterministic_and_merging_twice_changes_nothing(tmp_path):
    root = tmp_path / "atlas"
    for n in ("r1", "r2"): atlas.merge(world(tmp_path, n, uses=[use(STAIRS, "agree")] if n == "r2" else ()), root)
    once = tree(root)
    atlas.rebuild(root); atlas.merge(tmp_path / "runs" / "r2", root)
    assert tree(root) == once


def test_leaving_a_run_out_equals_rebuilding_without_it(tmp_path):
    full, without = tmp_path / "full", tmp_path / "without"
    for n in ("r1", "r2", "r3"): atlas.merge(world(tmp_path, n, dx=int(n[1]) % 2), full)
    for n in ("r1", "r3"): atlas.merge(tmp_path / "runs" / n, without)
    atlas.rebuild(full, skip=["r2"])
    assert tree(full) == tree(without)


def test_a_later_run_renumbers_nothing_and_old_uses_stay_attached(tmp_path):
    root = tmp_path / "atlas"
    atlas.merge(world(tmp_path, "r2", uses=[use("exit:r2:a1:2,2:UP", "agree")]), root)
    assert facts(root)["exit:r2:a1:2,2:UP"]["agreed"] == 1
    atlas.merge(world(tmp_path, "r1", dx=1), root)  # sorts first, so its frame and name become the atlas's (cells shifted by 1); r2's old key and cell still resolve
    f = facts(root)["exit:r1:a1:3,2:UP"]
    assert (f["runs"], f["agreed"], f["used"]) == (["r1", "r2"], 1, 1) and "exit:r2:a1:2,2:UP" not in facts(root)
    assert atlas.load(root).facts["exit:r1:a1:3,2:UP"]


def test_uses_of_facts_that_no_longer_exist_are_dropped_and_counted(tmp_path):
    root = tmp_path / "atlas"
    atlas.merge(world(tmp_path, "r1", uses=[use("exit:gone:a9:0,0:UP", "agree")]), root)
    assert json.loads((root / "summary.json").read_text())["dropped_uses"] == 1


# ---- tallies, in distinct runs ----
def tallied(tmp_path, measuring, uses_by_run, names=("ROOM", "ROOM")):
    """Runs r1..: those in `measuring` have the exit; others only the (named) rooms. uses_by_run: {run: [outcomes of its uses of the stairs]}."""
    root = tmp_path / "atlas"
    for n in sorted(set(measuring) | set(uses_by_run)):
        atlas.merge(world(tmp_path, n, exit=n in measuring, names=names, uses=[use(STAIRS, o) for o in uses_by_run.get(n, ())]), root)
    return root, facts(root)[STAIRS]


def test_an_exit_with_one_measuring_run_and_two_contradicting_runs_is_demoted_and_kept(tmp_path):
    root, f = tallied(tmp_path, ["r1"], {"r2": ["contradict"], "r3": ["contradict"]})
    assert (f["status"], f["contradicted"]) == ("demoted", 2) and f["id"] in facts(root)
    assert json.loads((root / "map.json").read_text())["exits"] == [] and STAIRS not in atlas.load(root).facts


def test_an_exit_measured_by_three_runs_is_not_demoted_by_two(tmp_path):
    _, f = tallied(tmp_path, ["r1", "r2", "r3"], {"r4": ["contradict"], "r5": ["contradict"]})
    assert (f["status"], f["contradicted"]) == ("active", 2)


def test_one_run_bumping_five_times_is_one_contradiction(tmp_path):
    _, f = tallied(tmp_path, ["r1"], {"r2": ["contradict"] * 5})
    assert (f["contradicted"], f["presses"]) == (1, {"contradict": 5}) and f["status"] == "active"


def test_interrupted_uses_never_demote(tmp_path):
    _, f = tallied(tmp_path, ["r1"], {"r2": ["interrupted"], "r3": ["interrupted"], "r4": ["interrupted"]})
    assert (f["interrupted"], f["contradicted"], f["status"]) == (3, 0, "active")


def test_later_agreements_restore_a_demoted_exit(tmp_path):
    _, f = tallied(tmp_path, ["r1"], {"r2": ["contradict"], "r3": ["contradict"], "r4": ["agree"], "r5": ["agree"]})
    assert (f["status"], f["agreed"]) == ("active", 2)  # support 1 + 2 - 1 = 2, against 2


def test_measurements_that_differ_take_the_majority_a_tie_is_not_routed_and_both_are_reported(tmp_path):
    root = tmp_path / "atlas"
    def run(n, to):
        make_run(tmp_path, n, [area("a1", room("T"), "ROOM"), area("a2", room("U")), area("a3", room("V"))], [("a1", (2, 2), "UP", to, (1, 1))]); return tmp_path / "runs" / n
    for n, to in (("r1", "a2"), ("r2", "a2"), ("r3", "a3")): atlas.merge(run(n, to), root)
    f = facts(root)[STAIRS]
    assert (f["value"], f["runs"], f["contradicted"], f["tied"]) == (["r1:a2", [1, 1]], ["r1", "r2"], 1, False)
    assert [c["id"] for c in json.loads((root / "summary.json").read_text())["conflicts"]] == [STAIRS]
    atlas.merge(run("r4", "a3"), root)  # now 2 against 2
    f = facts(root)[STAIRS]
    assert f["tied"] and f["status"] == "active" and json.loads((root / "map.json").read_text())["exits"] == []


def test_a_caption_guess_is_promoted_only_after_two_agreeing_measured_names(tmp_path):
    root = tmp_path / "atlas"
    atlas.merge(world(tmp_path, "r1", caption="a small town with houses"), root)
    atlas.merge(world(tmp_path, "r2", names=("PALLET TOWN", None)), root)
    assert (facts(root)["caption:r1:a1"]["source"], facts(root)["caption:r1:a1"]["agreed"]) == ("guess", 1)
    atlas.merge(world(tmp_path, "r3", names=("PALLET TOWN", None)), root)
    assert (facts(root)["caption:r1:a1"]["source"], facts(root)["caption:r1:a1"]["agreed"]) == ("measured", 2)


# ---- options and the storyline ----
def trace_row(step, place, target, effects, screen="world"): return {"step": step, "screen": screen, "place": place, "choice": {"verb": "x", "target": target}, "outcome": {"effects": effects, "wake": "w"}}


def test_option_outcomes_count_per_target_in_new_same_and_nothing(tmp_path):
    stairs, floor = ["a1", [2, 2], "UP"], ["a2", [1, 1], "DOWN"]
    rows = [trace_row(1, "a1", stairs, ["place_changes"]), trace_row(2, "a2", floor, ["no_change"]), trace_row(3, "a2", floor, ["no_change"]), trace_row(4, "a2", floor, ["view_scrolled"])]
    root = tmp_path / "atlas"; atlas.merge(world(tmp_path, "r1", trace=rows), root)
    opts = {f["key"][3]: f["value"] for f in facts(root).values() if f["kind"] == "option"}
    assert opts == {"UP": {"new": 1}, "DOWN": {"nothing": 2, "same": 1}}


def story(tmp_path, n, via):
    """A run whose first row is in a1 and whose second arrives in a2 by `via` (a target)."""
    return world(tmp_path, n, trace=[trace_row(1, "a1", via, ["place_changes"]), trace_row(2, "a2", None, [])])


def test_first_facts_are_keyed_by_event_seen_in_two_runs_ordered_and_layouts_are_not_shown(tmp_path):
    root = tmp_path / "atlas"
    for n, via in (("r1", ["a1", [2, 2], "UP"]), ("r2", ["a1", [2, 2], "UP"]), ("r3", ["a1", [2, 2], "UP"])): atlas.merge(story(tmp_path, n, via), root)
    atlas.merge(story(tmp_path, "r4", ["layoutX", "row"]), root)  # a run that only saw a menu layout once
    shown = atlas.load(root).story
    assert [f["key"] for f in shown] == [["area", "r1:a1"], ["area", "r1:a2"]] and all(len(f["runs"]) >= 2 for f in shown)
    assert any(f["key"][0] == "layout" for f in facts(root).values() if f["kind"] == "first")  # kept
    assert [f["value"]["target"] for f in shown][1] == ["edge", "r1:a1", [2, 2], "UP"] and shown[0]["order"] <= shown[1]["order"]


def test_three_runs_reaching_an_area_by_different_doors_give_one_fact(tmp_path):
    root = tmp_path / "atlas"
    for n, via in (("r1", ["a1", [2, 2], "UP"]), ("r2", ["a1", [2, 2], "UP"]), ("r3", ["a1", [3, 3], "UP"])): atlas.merge(story(tmp_path, n, via), root)
    (f,) = [f for f in facts(root).values() if f["key"] == ["area", "r1:a2"]]
    assert f["runs"] == ["r1", "r2", "r3"] and f["value"]["target"] == ["edge", "r1:a1", [2, 2], "UP"]  # the commonest door


# ---- row stores ----
def test_letter_votes_merge_only_for_glyphs_confident_in_that_run(tmp_path):
    votes = [{"glyph": "g1", "char": "A", "run": "r1", "source": "guess", "step": 1}, {"glyph": "g1", "char": "A", "run": "r1", "source": "guess", "step": 2},
             {"glyph": "g2", "char": "B", "run": "r1", "source": "guess", "step": 3}, {"glyph": "g3", "char": "C", "run": "seed", "source": "guess", "step": 0}]
    root = tmp_path / "atlas"; atlas.merge(world(tmp_path, "r1", **{"letters.jsonl": votes}), root)
    assert [r["glyph"] for r in map(json.loads, (root / "letters.jsonl").read_text().splitlines())] == ["g1", "g1"]  # g2 has one vote; g3 is the seed's


def test_looks_keep_measured_rows_only_and_the_seed_comes_first(tmp_path):
    (tmp_path / "seed" / "looks").mkdir(); (tmp_path / "seed" / "looks" / "pokemon_red.v2.jsonl").write_text(json.dumps({"id": "s", "run": "old"}) + "\n", encoding="utf-8")
    rows = [{"id": "m", "look": "L1", "run": "r1", "source": "measured"}, {"id": "g", "look": "L2", "run": "r1", "source": "guess"}, {"id": "o", "look": "L3", "run": "other", "source": "measured"}]
    root = tmp_path / "atlas"; atlas.merge(world(tmp_path, "r1", **{"looks.jsonl": rows}), root)
    assert [json.loads(l)["id"] for l in (root / "looks.jsonl").read_text().splitlines()] == ["s", "m"]


# ---- the atlas in a Map, and the report ----
def view(tag, at, dx=0, dy=0, cut=False):
    cells = [[f"{tag}{at[0] + c - PLAYER[0]},{at[1] + r - PLAYER[1]}" for c in range(COLS)] for r in range(ROWS)]
    return View(cells, [], "open", tuple(at), cut)


def big(tag, w=12, h=12): return [[x, y, f"{tag}{x},{y}"] for x in range(w) for y in range(h)]


def test_atlas_mode_places_a_known_view_and_gives_an_unknown_one_a_fresh_id(tmp_path):
    root = tmp_path / "atlas"
    make_run(tmp_path, "r1", [area("a1", big("T")), area("a2", big("U"))], [("a1", (5, 5), "UP", "a2", (4, 4))], edges=[{"area": "a1", "pos": [5, 5], "dir": "UP", "asked": {"text": 1}, "said": "hi", "source": "measured"}])
    atlas.merge(tmp_path / "runs" / "r1", root)
    m = Map.load(root, "atlas", folder=tmp_path / "mem")
    assert m.area is None and all(e.source == "atlas" and not e.asked and not e.said for e in m.edges.values()) and len(m.edges) == 1  # geometry and exits only
    m.see(view("T", (5, 5)), 1); assert (m.area, m.pos) == ("r1:a1", (5, 5))
    other = Map.load(root, "atlas", folder=tmp_path / "mem2"); other.see(view("Z", (5, 5)), 1)
    assert not other.areas[other.area].atlas and "r1:a1" in other.areas  # a fresh id that cannot collide with an atlas id


def centers(tmp_path, names=(None, None)):
    """Two towns' Pokemon Centers look the same (tag C) but have their own door; outside each is its own (tag r1, r2)."""
    root = tmp_path / "atlas"
    for n, door, name in (("r1", (3, 3), names[0]), ("r2", (4, 4), names[1])): make_run(tmp_path, n, [area("a1", big("C"), name), area("a2", big(n))], [("a1", door, "DOWN", "a2", (6, 6))])
    for n in ("r1", "r2"): atlas.merge(tmp_path / "runs" / n, root)
    return root


def test_identical_interiors_stay_apart_in_the_atlas_and_a_known_exit_settles_which_one_it_was(tmp_path):
    m = Map.load(centers(tmp_path), "atlas", folder=tmp_path / "mem")
    assert {"r1:a1", "r2:a1"} <= set(m.areas)  # not merged: nothing corroborates it
    m.see(view("C", (5, 5)), 1)
    fresh = m.area; assert not m.areas[fresh].atlas and set(m.areas[fresh].cands) == {"r1:a1", "r2:a1"}  # both match the view: a fresh area, none picked
    m.moved("LEFT", "moved", view("C", (4, 5)), 2); m.moved("UP", "moved", view("C", (4, 4)), 3)  # to the door cell of r2's center
    m.moved("DOWN", "cut", view("r2", (6, 6), cut=True), 4)
    assert (m.area, fresh in m.areas) == ("r2:a2", False)  # r2's center has that exit: the fresh area joined it, with its walked cells and the press tally
    assert m.edges[("r2:a1", (4, 4), "DOWN")].tally["blocked"] == 0 and m.areas["r2:a1"].walked >= {(5, 5), (4, 5), (4, 4)}


def test_a_name_read_settles_which_one_too(tmp_path):
    class Signs:
        def label(self, look): return ("sign", "measured") if look == "C3,4" else None
    m = Map.load(centers(tmp_path, ("VIRIDIAN CENTER", "PEWTER CENTER")), "atlas", folder=tmp_path / "mem", looks=Signs())
    m.see(view("C", (3, 3)), 1); fresh = m.area; assert not m.areas[fresh].atlas
    m.name_here("PEWTER CENTER" + chr(10) + "welcome", 2)  # facing the sign cell below
    assert (m.area, fresh in m.areas) == ("r2:a1", False)


def test_a_known_exit_goes_to_its_stored_destination_when_the_view_agrees(tmp_path):
    root = tmp_path / "atlas"
    make_run(tmp_path, "r1", [area("a1", big("T")), area("a2", big("U"))], [("a1", (5, 5), "UP", "a2", (4, 4))])
    atlas.merge(tmp_path / "runs" / "r1", root)
    m = Map.load(root, "atlas", folder=tmp_path / "mem"); m.see(view("T", (5, 5)), 1)
    m.moved("UP", "cut", view("U", (4, 4), cut=True), 2)
    assert (m.area, m.pos, m.arrived) == ("r1:a2", (4, 4), True)


def test_the_report_names_what_the_run_taught(tmp_path):
    root = tmp_path / "atlas"
    for n in ("r1", "r2"): atlas.merge(world(tmp_path, n), root)
    run = world(tmp_path, "r3", uses=[use(STAIRS, "agree"), use(STAIRS, "interrupted"), use("exit:r1:a1:2,2:UP", "contradict")])
    atlas.merge(run, root); out = atlas.report(run, root)
    assert (out["used"], out["agreed"], out["contradicted"], out["interrupted"]) == (1, 1, 1, 1) and out["loaded"]["exit"] == 1
    assert (run / "atlas_report.md").exists() and json.loads((run / "atlas_report.json").read_text())["top_agreed"][0][0] == STAIRS


# ---- M3: static cells, the boot anchor, interiors by their parent door, records across runs ----
def voted(cells, noisy):
    """An area whose `noisy` cells (a person standing there in half the visits) have split votes."""
    a = area("a1", cells, "HALL"); a["votes"] = [[x, y, {look: 2, "man": 2} if (x, y) in noisy else {look: 4}] for x, y, look in cells]
    return a


def test_cells_with_split_votes_do_not_decide_whether_two_runs_saw_the_same_room(tmp_path):
    root = tmp_path / "atlas"; base = room("F", w=8, h=6); noisy = {(x, y) for x in range(4) for y in range(3)}  # 12 of 48 cells differ between the runs (75% raw agreement)
    seen = [[x, y, "man" if (x, y) in noisy else look] for x, y, look in base]
    make_run(tmp_path, "r1", [voted(base, noisy)]); make_run(tmp_path, "r2", [voted(seen, noisy)])
    for n in ("r1", "r2"): atlas.merge(tmp_path / "runs" / n, root)
    assert len(json.loads((root / "map.json").read_text())["areas"]) == 1


def boot_run(tmp, name, cells):
    return make_run(tmp, name, [{**area("a0", []), "walked": []}, area("a1", cells)])  # the intro has no cells; a1 is the room the run woke up in


def test_the_room_two_boot_runs_woke_up_in_is_one_area_at_the_looser_agreement(tmp_path):
    root = tmp_path / "atlas"; base = room("F", w=8, h=6)
    other = [[x, y, "wall" if (x < 2 and y < 4) else look] for x, y, look in base]  # 8 of 48 cells differ: 83% agree, under AGREE (.9), over ANCHOR_AGREE (.8)
    boot_run(tmp_path, "r1", base); boot_run(tmp_path, "r2", other)
    for n in ("r1", "r2"): atlas.merge(tmp_path / "runs" / n, root)
    assert [a["id"] for a in json.loads((root / "map.json").read_text())["areas"]] == ["r1:a1"]
    other_run = make_run(tmp_path, "r3", [area("a1", other)])  # not a boot run: no anchor, 83% is not a match
    atlas.merge(other_run, root)
    assert len(json.loads((root / "map.json").read_text())["areas"]) == 2 and json.loads((root / "summary.json").read_text())["anchors"] == ["r1:a1", "r2:a1"]


def test_identical_interiors_hanging_from_different_doors_are_different_rooms(tmp_path):
    root = tmp_path / "atlas"
    for n in ("r1", "r2"):
        make_run(tmp_path, n, [area("a1", room("T", w=10, h=10), "TOWN"), area("a2", room("H"), "HOUSE"), area("a3", room("H"), "HOUSE")],
                 [("a1", (1, 1), "UP", "a2", (2, 2)), ("a1", (7, 7), "UP", "a3", (2, 2))])
        atlas.merge(tmp_path / "runs" / n, root)
    doc = json.loads((root / "map.json").read_text())
    assert sorted(a["id"] for a in doc["areas"]) == ["r1:a1", "r1:a2", "r1:a3"] and doc["areas"][0]["id"] and json.loads((root / "summary.json").read_text())["inconsistent_offsets"] == 0


def rec(i, kind, **kw): return {"id": i, "kind": kind, "names": {}, "looks": [], "caption": None, "where": {}, "door": None, "area": None, "against": {}, "last": 0, "confirmed": -10 ** 6, **kw}


def link(a, rel, b, n=1, against=0): return {"a": a, "relation": rel, "b": b, "source": "seen", "n": n, "against": against, "last": 1}


def with_records(tmp, name, dx=0):
    run = world(tmp, name, dx=dx, dy=dx, names=("TOWN", "LAB"))
    doc = {"records": [rec("R1", "place", area="a1", names={"TOWN": {"sign": 1}}), rec("R2", "place", area="a2", names={"LAB": {"sign": 1}}, door=["a1", 2 + dx, 2 + dx, "UP"]),
                       rec("R3", "person", names={"Oak": {"said": 2}}, looks=["man"], where={f"a1|{3 + dx}|{3 + dx}": 2}), rec("R4", "person", looks=["kid"], where={f"a2|1|1": 1})],
           "links": [link("R3", "at", "R1"), link("R3", "said", "text:hello"), link("R2", "inside", "R1"), link("R4", "at", "R2", n=1, against=2), link("R3", "targets", "L1")], "keys": {}}
    (run / "memory" / "records.json").write_text(json.dumps(doc), encoding="utf-8")
    return run


def test_records_and_links_merge_across_runs_in_atlas_ids_tagged_with_their_runs(tmp_path):
    root = tmp_path / "atlas"
    atlas.merge(with_records(tmp_path, "r1"), root); atlas.merge(with_records(tmp_path, "r2", dx=3), root)
    doc = json.loads((root / "records.json").read_text()); recs = {r["id"]: r for r in doc["records"]}
    assert set(recs) == {"P:r1:a1", "P:r1:a2", "O:N:oak", "O:L:person:kid:r1:a2"}
    assert recs["O:N:oak"]["runs"] == ["r1", "r2"] and recs["O:N:oak"]["names"] == {"Oak": {"said": 4}} and recs["O:N:oak"]["where"] == {"r1:a1|3|3": 4}  # both runs' sightings, in the atlas frame
    assert recs["P:r1:a2"]["door"] == ["r1:a1", 2, 2, "UP"]
    links = {(l["a"], l["relation"], l["b"]): l for l in doc["links"]}
    assert links["O:N:oak", "at", "P:r1:a1"]["n"] == 2 and links["O:N:oak", "said", "text:hello"]["runs"] == ["r1", "r2"] and links["P:r1:a2", "inside", "P:r1:a1"]["source"] == "guess"
    assert links["O:L:person:kid:r1:a2", "at", "P:r1:a2"]["against"] == 2 and not any(b == "L1" for _, _, b in links)  # leads are per run


def test_a_warm_run_loads_the_records_as_guesses_and_keeps_its_own_beside_them(tmp_path):
    from player.records import Records
    root = tmp_path / "atlas"; atlas.merge(with_records(tmp_path, "r1"), root)
    (tmp_path / "mem").mkdir(); rs = Records(tmp_path / "mem", atlas=root / "records.json")
    assert rs.of_area("r1:a1").id == "P:r1:a1" and rs.by_name("Oak").runs == ["r1"] and all(l["source"] == "guess" for l in rs.links.values())
    own = rs.new("person", 5); rs.link(own.id, "at", "P:r1:a1", "seen", 5); rs.save()
    again = Records(tmp_path / "mem", atlas=root / "records.json")  # resumed: the atlas ones are not loaded twice
    assert len(again.recs) == len(rs.recs) and again.recs[own.id].runs == [] and again.links[own.id, "at", "P:r1:a1"]["source"] == "seen"
