import importlib
import json
import sys
from collections import Counter, defaultdict

from PIL import Image

import scripts.audit_memory as audit
from scripts.audit_memory import AuditReplay, score_records


def score(tmp_path, trace, truth, *, entities=(), crossings=(), text=()):
    memory = tmp_path / "memory"
    memory.mkdir(exist_ok=True)
    (memory / "entities.jsonl").write_text("".join(json.dumps(r) + "\n" for r in entities), encoding="utf-8")
    (memory / "crossings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in crossings), encoding="utf-8")
    return score_records(trace, truth, memory, {"text": list(text)})


def world(step, place="p", *, map_id=0, tile=(0, 0), **extra):
    return {"step": step, "screen": "world", "place": place, "tile": list(tile), **extra}


def test_places_report_impurity_merges_and_splits(tmp_path):
    trace = [world(0, "p"), world(1, "p"), world(2, "q")]
    truth = [{"step": 1, "map": 0}, {"step": 2, "map": 12}, {"step": 3, "map": 12}]
    m = score(tmp_path, trace, truth)["M1"]
    assert m["purity"] < 1
    assert m["outdoor_merge"]
    assert m["mixed"]["p"] == {"0x00": 1, "0x0c": 1}
    assert m["splits"]["0x0c"] == 2


def test_positions_use_modal_offset_and_count_jumps(tmp_path):
    trace = [world(0, tile=(1, 1)), world(1, tile=(2, 1)), world(2, tile=(3, 1))]
    truth = [{"step": 1, "map": 0, "x": 5, "y": 5}, {"step": 2, "map": 0, "x": 6, "y": 5},
             {"step": 3, "map": 0, "x": 9, "y": 5}]
    m = score(tmp_path, trace, truth)["M2"]
    assert m["drift_rate"] == 1 / 3
    assert m["jumps"] == 1
    steady = score(tmp_path, trace[:2], truth[:2])["M2"]
    assert steady["drift_rate"] == 0


def test_things_find_phantoms_and_stale_selected_options(tmp_path):
    trace = [
        world(0, "a", map_id=0, entities=[{"id": "npc1", "kind": "npc", "at": [0.8, 0.8]}]),
        world(1, "b", map_id=12, entities=[], options=[{"n": 1, "label": "go to NPC, not on screen", "target": "npc1"}],
              option={"n": 1, "label": "go to NPC, not on screen"}),
    ]
    truth = [{"step": 0, "map": 0, "sprites": [{"slot": 0, "x": 64, "y": 60}, {"slot": 1, "x": 64, "y": 60}]},
             {"step": 1, "map": 12, "sprites": [{"slot": 0, "x": 64, "y": 60}]}]
    m = score(tmp_path, trace, truth)["M3"]
    assert m["phantom"] == 1
    assert m["ghost_options"] == 1
    assert m["ghost_chosen"] == 1


def test_phantom_check_uses_pre_action_truth_not_next_step(tmp_path):
    # Belief cell (4, 3) matches the sprite before the action (step 0) but not after it (step 1).
    trace = [world(0, "a", entities=[{"id": "npc1", "kind": "npc", "at": [0.4, 0.4]}])]
    truth = [{"step": 0, "map": 0, "sprites": [{"slot": 1, "x": 64, "y": 44}]},
             {"step": 1, "map": 0, "sprites": [{"slot": 1, "x": 160, "y": 44}]}]
    m = score(tmp_path, trace, truth)["M3"]
    assert m["phantom"] == 0
    assert m["missed"] == 0


def test_names_track_relative_kind_and_name_changes(tmp_path):
    trace = [world(0, entities=[{"id": "e1", "kind": "exit: north", "name": "exit"}]),
             world(1, entities=[{"id": "e1", "kind": "exit: south", "name": "exit south"}])]
    m = score(tmp_path, trace, [{"step": 0, "map": 0}, {"step": 1, "map": 0}],
              entities=[{"id": "e1", "kind": "exit: south", "name": "exit south"}])["M4"]
    assert m["kind_flips"] == ["e1"]
    assert m["synonym_churn"] == ["e1"]
    assert m["category_flips"] == []
    assert m["relative_names"] == ["e1"]


def test_kind_churn_splits_synonyms_from_category_changes(tmp_path):
    trace = [world(0, entities=[{"id": "o1", "kind": "object", "name": "table"},
                                {"id": "x1", "kind": "exit: north", "name": "exit"}]),
             world(1, entities=[{"id": "o1", "kind": "furniture", "name": "table"},
                                {"id": "x1", "kind": "tree", "name": "exit"}])]
    m = score(tmp_path, trace, [{"step": 0, "map": 0}, {"step": 1, "map": 0}])["M4"]
    assert m["kind_flips"] == ["o1", "x1"]
    assert m["synonym_churn"] == ["o1"]
    assert m["category_flips"] == ["x1"]
    assert m["headline"] == 1


def test_exits_mark_seamless_miss_and_inconsistent_keys(tmp_path):
    trace = [world(1, "p", next_place="p", tile=(0, 0), scene_cut=False),
             world(2, "p", next_place="q", tile=(1, 2), exit_key=[1, 2], scene_cut=False),
             world(3, "p", next_place="q", tile=(1, 2), exit_key=[1, 2], scene_cut=False)]
    truth = [{"step": 1, "map": 0}, {"step": 2, "map": 12}, {"step": 3, "map": 1}, {"step": 4, "map": 2}]
    m = score(tmp_path, trace, truth, crossings=[{"id": "p@1,2>q", "n": 2, "last": 3}])["M5"]
    assert m["missed"] == 1
    assert m["seamless"] == 1
    assert "p@1,2>q" in m["inconsistent"]


def test_text_filing_uses_place_majority_map(tmp_path):
    trace = [world(0, "p"), world(1, "p")]
    truth = [{"step": 1, "map": 0}, {"step": 2, "map": 12}]
    m = score(tmp_path, trace, truth, text=[{"step": 2, "place": "p", "text": "hello"}])["M6"]
    assert m["misfiled"] == 1
    assert m["share"] == 1


def test_replay_uses_ordered_recorded_perception_without_http(tmp_path, monkeypatch):
    import scripts.audit_memory as audit

    monkeypatch.setattr(audit.eval_act, "MODEL_CACHE", tmp_path / "cache")
    audit.eval_act.MODEL_CACHE.mkdir()

    class Model:
        def _key(self, *args):
            return "not-cached"

        def ask(self, *args, **kwargs):
            raise AssertionError("cached response path should be stubbed by Replay")

    replay = object.__new__(AuditReplay)
    replay.real = Model()
    replay.step = 7
    replay.perceptions = defaultdict(list, {7: [
        {"response": '{"entities":[{"name":"first"}]}'},
        {"response": '{"entities":[{"name":"second"}]}'},
    ]})
    replay.perception_cursor = Counter()
    replay.perception_fallbacks = replay.misses = 0
    replay.miss_steps = []
    replay._post = lambda payload: (_ for _ in ()).throw(AssertionError("HTTP guard called"))
    monkeypatch.setattr(audit.eval_act.Replay, "ask", lambda self, *args, **kwargs:
                        type("Cached", (), {"data": {"entities": [{"name": "cached"}]}})())
    (audit.eval_act.MODEL_CACHE / "not-cached.json").write_text("{}", encoding="utf-8")
    cached = replay.ask("s", "u", role="perceiver")
    (audit.eval_act.MODEL_CACHE / "not-cached.json").unlink()
    fallback = replay.ask("s", "u", role="perceiver")
    assert cached.data["entities"][0]["name"] == "cached"
    assert fallback.data["entities"][0]["name"] == "second"
    assert replay.perception_fallbacks == 1
    assert replay.miss_steps == [7]


def _keys_replay(presses, *, keys=True):
    replay = object.__new__(AuditReplay)
    replay.rec = type("Rec", (), {"presses": presses})()
    replay.step, replay.cases, replay.found, replay.keys_mode = 7, {7}, {}, keys
    replay._exits_now = lambda perception: []
    return replay


def test_keys_mode_presses_recorded_keys_through_buttons_option():
    replay = _keys_replay({7: ["UP", "A"]})
    options = [{"n": 1, "tool": "approach", "label": "talk to Mom"}, {"n": 2, "tool": "buttons", "label": "press buttons"}]
    act = replay._act(None, {}, "", options, [], [])
    assert act.action == {"buttons": ["UP", "A"]}
    assert act.option == 2
    assert replay.options_now is options
    assert replay.found[7]["options"] is options


def test_keys_mode_without_buttons_option_falls_back_to_option_matching(monkeypatch):
    import scripts.audit_memory as audit

    monkeypatch.setattr(audit.eval_act.Replay, "_act", lambda self, *args: "parent")
    replay = _keys_replay({7: ["UP"]})
    assert replay._act(None, {}, "", [{"n": 1, "tool": "approach"}], [], []) == "parent"


def test_choices_mode_keeps_parent_option_matching(monkeypatch):
    import scripts.audit_memory as audit

    monkeypatch.setattr(audit.eval_act.Replay, "_act", lambda self, *args: "parent")
    replay = _keys_replay({7: ["UP"]}, keys=False)
    options = [{"n": 2, "tool": "buttons"}]
    assert replay._act(None, {}, "", options, [], []) == "parent"


def test_looks_copy_lands_in_out_dir_and_leaves_source_unchanged(tmp_path, monkeypatch):
    import scripts.audit_memory as audit

    source = tmp_path / "runs" / "looks" / "pokemon_red.jsonl"
    source.parent.mkdir(parents=True)
    source.write_text('{"id": "a"}\n', encoding="utf-8")
    monkeypatch.setattr(audit, "LOOKS", source)
    out = tmp_path / "out"
    out.mkdir()
    copy = audit._copy_looks(out)
    assert copy == out / "looks.jsonl"
    assert copy.read_text(encoding="utf-8") == '{"id": "a"}\n'
    copy.write_text('{"id": "a"}\n{"id": "b"}\n', encoding="utf-8")
    assert source.read_text(encoding="utf-8") == '{"id": "a"}\n'


def write_tiny_run(root):
    """A 4-step run: one trace row per step, RAM truth one row ahead, and calls by role."""
    root.mkdir(parents=True, exist_ok=True)
    trace = [{"step": s, "screen": "world", "place": "p", "next_place": "p", "tile": [s, 1]} for s in range(1, 5)]
    truth = [{"step": s, "map": 0, "x": s + 3, "y": 4, "battle": 0, "text_box": False, "screen_text": "", "sprites": []} for s in range(1, 6)]
    calls = [{"role": "perceiver", "step": 1, "response": '{"screen":"world","text":""}'},
             {"role": "perceiver", "step": 2, "response": '{"screen":"world","text":""}'},
             {"role": "act", "step": 1}, {"role": "act", "step": 2}, {"role": "plan", "step": 1}]
    for name, rows in (("trace.jsonl", trace), ("truth.jsonl", truth), ("calls.jsonl", calls)):
        (root / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return root


def test_score_and_parity_run_without_the_loop_modules(tmp_path, monkeypatch):
    for name in ("agent.loop", "agent.act", "scripts.eval_act"):
        monkeypatch.setitem(sys.modules, name, None)  # any import of these now raises ImportError
    monkeypatch.delitem(sys.modules, "scripts.audit_memory", raising=False)
    fresh = importlib.import_module("scripts.audit_memory")
    run = write_tiny_run(tmp_path / "tiny")
    trace, truth = fresh._jsonl(run / "trace.jsonl"), fresh._jsonl(run / "truth.jsonl")
    assert fresh.score_records(trace, truth, run / "memory")["M2"]["steps"] == 4
    facts = fresh.parity_facts(run)
    assert set(facts) == {"position", "place", "exits", "screen_kind", "text", "characters", "calls_per_step", "novel_frames"}


def test_parity_is_byte_identical_on_two_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path / "runs"))
    write_tiny_run(tmp_path / "runs" / "tiny")
    monkeypatch.chdir(tmp_path)
    outputs = [tmp_path / ".tmp" / "audit" / "parity.json", tmp_path / ".tmp" / "audit" / "parity.md"]
    audit.main(["parity", "tiny"])
    first = [p.read_bytes() for p in outputs]
    audit.main(["parity", "tiny"])
    assert [p.read_bytes() for p in outputs] == first


def test_parity_calls_per_step_counts_rows_by_role(tmp_path):
    facts = audit.parity_facts(write_tiny_run(tmp_path / "tiny"))
    assert facts["calls_per_step"]["roles"] == {"act": 2, "perceiver": 2, "plan": 1}
    assert audit._finish(facts["calls_per_step"])["rate"] == 1.25


def test_collision_counts_look_answers_against_the_passable_grid(tmp_path):
    run = tmp_path / "run"
    (run / "checkpoint" / "000000").mkdir(parents=True)
    (run / "checkpoint" / "000000" / "pyboy.state").write_bytes(b"")
    passable = [[True] * 10 for _ in range(9)]
    passable[0][0] = False  # the one blocked cell the looks get wrong

    class Env:
        def load(self, path):
            self.loaded = path

        def screenshot(self):
            return Image.new("RGB", (160, 144))  # every cell the same look: all answered "passable"

        def close(self):
            self.closed = True

    class Looks:
        def outcomes(self, look, direction):
            return Counter({"moved": 3, "blocked": 1})

    row = audit._collision(run, make_env=Env, world=lambda env: {"passable": passable}, looks=Looks())
    assert row == {"agree": 89, "total": 90, "cells": 90, "_text": {"agree": 0, "total": 0, "ratio_sum": 0.0}}
