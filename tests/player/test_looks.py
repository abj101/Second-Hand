import json

import numpy as np
import pytest
from PIL import Image

from player import looks
from player.looks import LookTable, agreement, migrate, migration_check

AT = dict(place="p", cell=(1, 1), step=1)


def rows(path): return [json.loads(l) for l in path.read_text().splitlines()]


def put(path, *items): path.write_text("".join(json.dumps(i) + "\n" for i in items))


def tile(seed, shape=(16, 16)): return Image.fromarray(np.random.default_rng(seed).integers(0, 256, shape, dtype=np.uint8))


def test_same_rows_do_not_pool_outcomes_between_looks(tmp_path):
    p = tmp_path / "s.jsonl"
    put(p, {"id": "a|r|UP:moved", "look": "a", "label": "UP:moved", "run": "r", "n": 4},
        {"id": "b|r|UP:blocked", "look": "b", "label": "UP:blocked", "run": "r", "n": 5},
        {"id": "a|b|same", "look": "a", "other": "b", "label": "same", "run": "r"},
        {"id": "b|c|same", "look": "b", "other": "c", "label": "same", "run": "r"})
    t = LookTable(p, "r")
    assert dict(t.counts("a", "UP")) == {"moved": 4} and dict(t.counts("b", "UP")) == {"blocked": 5}
    assert t.members("a") == ["a"] and t.link("a", "c", "p", (0, 0), 1) is None and len(rows(p)) == 4


def test_a_press_outcomes_count_per_look_like_directions(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    for _ in range(3): t.record("x", "A", "event", **AT)
    t.record("x", "UP", "moved", **AT)
    assert dict(t.counts("x", "A")) == {"event": 3} and t.expect("x", "A") == ("event", 1.0, 3)
    saved = rows(tmp_path / "s.jsonl")
    assert {r["source"] for r in saved} == {"measured"} and {r["run"] for r in saved} == {"r"}
    assert t.add("x", "A:event", "p", (1, 1), 2)["n"] == 4


def test_outcome_rows_stop_at_the_cap(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    for _ in range(25): t.record("x", "UP", "moved", **AT)
    assert t.counts("x", "UP")["moved"] == 20 and len(rows(tmp_path / "s.jsonl")) == 20


def test_this_runs_counts_win_once_they_reach_min_trials(tmp_path):
    p = tmp_path / "s.jsonl"
    put(p, {"id": "a|old|UP:moved", "look": "a", "label": "UP:moved", "run": "old", "n": 10})
    t = LookTable(p, "new")
    assert dict(t.counts("a", "UP")) == {"moved": 10}  # pooled while this run has little
    t.record("a", "UP", "blocked", **AT); t.record("a", "UP", "blocked", **AT)
    assert dict(t.counts("a", "UP")) == {"moved": 10, "blocked": 2}
    t.record("a", "UP", "blocked", **AT)
    assert dict(t.counts("a", "UP")) == {"blocked": 3}


def test_expect_needs_min_trials(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    t.record("a", "UP", "moved", **AT); t.record("a", "UP", "moved", **AT)
    assert t.expect("a", "UP") is None
    t.record("a", "UP", "blocked", **AT)
    assert t.expect("a", "UP") == ("moved", pytest.approx(2 / 3), 3)


def test_measured_label_beats_a_guess_and_a_contradicted_guess_is_hidden(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    t.set_label("w", "wall", "guess", step=1)
    for _ in range(3): t.record("w", "UP", "moved", **AT)
    assert t.label("w") is None  # a wall that was walked through
    t.set_label("w", "door", "guess", step=2)
    assert t.label("w") is None  # a door that never cut
    t.set_label("w", "floor", "guess", step=3)
    assert t.label("w") == ("floor", "guess")  # newest guess standing
    t.set_label("w", "stairs", "measured", step=4)
    assert t.label("w") == ("stairs", "measured")
    assert LookTable(tmp_path / "s.jsonl", "r2").label("w") == ("stairs", "measured")  # survives a reload


def test_an_old_bare_fact_row_is_a_measured_label(tmp_path):
    p = tmp_path / "s.jsonl"
    put(p, {"id": "a|r|p@1,1|wall", "look": "a", "label": "wall", "run": "r"})
    assert LookTable(p, "r").label("a") == ("wall", "measured")


def test_label_outside_the_kind_list_is_refused(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    with pytest.raises(ValueError): t.set_label("a", "lava", "guess", step=1)
    assert not (tmp_path / "s.jsonl").exists()


def test_near_returns_the_known_look_under_a_partly_covered_tile(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    base = tile(1); t.record("known", "UP", "moved", tile=base, **AT)
    t.record("other", "UP", "moved", tile=tile(2), **AT)
    covered = np.asarray(base).copy(); covered[:3] = 0  # a character over the top 3 rows
    look, score = t.near(Image.fromarray(covered))
    assert look == "known" and 0.75 <= score < 1
    assert t.near(tile(3)) is None
    assert (tmp_path / "s.crops" / "known.png").exists()


def test_unknown_lists_new_looks_once_in_order(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r")
    t.record("seen", "UP", "moved", **AT); t.set_label("named", "sign", "game", step=1)
    assert t.unknown(["z", "seen", "y", "z", "named", "x"]) == ["z", "y", "x"]


def test_migrate_drops_same_rows_marks_source_and_never_writes_the_source_file(tmp_path):
    src, dst = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    put(src, {"id": "a|r|UP:moved", "look": "a", "label": "UP:moved", "run": "r", "n": 2},
        {"id": "a|r|p@1,1|floor", "look": "a", "label": "floor", "run": "r"},
        {"id": "a|b|same", "look": "a", "other": "b", "label": "same", "run": "r"})
    before = src.read_bytes()
    assert migrate(src, dst) == {"UP": 1, "fact:floor": 1, "same (dropped)": 1}
    assert src.read_bytes() == before
    out = rows(dst)
    assert [r["label"] for r in out] == ["UP:moved", "floor"] and {r["source"] for r in out} == {"measured"}
    with pytest.raises(FileExistsError): migrate(src, dst)
    migrate(src, dst, force=True)


def test_agreement_counts_trials_matching_the_majority(tmp_path):
    p = tmp_path / "s.jsonl"
    put(p, {"id": "a|r1|UP:moved", "look": "a", "label": "UP:moved", "run": "r1", "n": 4},
        {"id": "a|r2|UP:blocked", "look": "a", "label": "UP:blocked", "run": "r2", "n": 1},
        {"id": "b|r1|UP:moved", "look": "b", "label": "UP:moved", "run": "r1", "n": 2})  # b: below min_trials
    assert agreement(LookTable(p, "x")) == {"pairs": 1, "trials": 5, "agree": 4, "rate": 0.8}


def test_migration_is_exact_rows_and_last_row_counts(tmp_path):
    src, dst = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    put(src, {"id": "a|r|UP:moved", "look": "a", "label": "UP:moved", "run": "r", "n": 1},
        {"id": "a|r|UP:moved", "look": "a", "label": "UP:moved", "run": "r", "n": 3},  # re-appended with a growing n: last row wins
        {"id": "a|s|UP:blocked", "look": "a", "label": "UP:blocked", "run": "s"},  # no n: counts 1
        {"id": "b|r|DOWN:carried:2", "look": "b", "label": "DOWN:carried:2", "run": "r", "n": 2},
        {"id": "a|b|same", "look": "a", "other": "b", "label": "same", "run": "r"},
        {"id": "a|r|p@1,1|wall", "look": "a", "label": "wall", "run": "r"})
    migrate(src, dst)
    check = migration_check(src, dst)
    assert check["rows_read"] == 6 and check["same_rows"] == 1 and check["rows_written"] == 5 and check["rows_exact"] and check["counts_exact"]
    assert dict(LookTable(dst, "x")._pooled("a", "UP")) == {"moved": 3, "blocked": 1}
    with dst.open("a") as f: f.write(json.dumps({"id": "a|t|UP:moved", "look": "a", "label": "UP:moved", "run": "t", "n": 1}) + chr(10))
    assert not migration_check(src, dst)["counts_exact"]  # a tampered store is caught


def test_skip_run_leaves_a_runs_own_rows_out(tmp_path):
    p = tmp_path / "s.jsonl"
    put(p, {"id": "a|r1|UP:moved", "look": "a", "label": "UP:moved", "run": "r1", "n": 5},
        {"id": "a|r2|UP:blocked", "look": "a", "label": "UP:blocked", "run": "r2", "n": 4})
    assert dict(LookTable(p, "x", skip_run="r1").counts("a", "UP")) == {"blocked": 4}


def test_crops_folder_can_be_placed_elsewhere(tmp_path):
    t = LookTable(tmp_path / "s.jsonl", "r", crops=tmp_path / "pics")
    t.record("a", "UP", "moved", tile=tile(5), **AT)
    assert (tmp_path / "pics" / "a.png").exists() and not (tmp_path / "s.crops").exists()
