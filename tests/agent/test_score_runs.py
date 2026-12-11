import json

import pytest

from scripts.ab_gate import gate
from scripts.score_runs import score


def _write(folder, trace=(), truth=(), calls=(), plan=None):
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in (("trace.jsonl", trace), ("truth.jsonl", truth), ("calls.jsonl", calls)):
        (folder / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    if plan is not None:
        (folder / "memory").mkdir(exist_ok=True)
        (folder / "memory" / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return folder


def _trace(step, actions=None, verb="step"):
    row = {"step": step, "choice": {"verb": verb, "text": "", "why": ""}}
    if actions is not None:
        row["actions"] = actions
    return row


def _truth(step, map_id=0, party=0, text_box=False):
    return {"step": step, "map": map_id, "party": party, "text_box": text_box}


def _maps_run(tmp_path, maps):
    decisions = range(1, len(maps) + 1)
    return _write(tmp_path / "run", [_trace(s) for s in decisions], [_truth(s, m) for s, m in zip(decisions, maps)])


def test_aba_b_pattern_counts_one_pingpong(tmp_path):
    assert score(_maps_run(tmp_path, [0, 37, 0, 37]))["pingpongs"] == 1


def test_a_b_c_b_pattern_is_not_a_pingpong(tmp_path):
    assert score(_maps_run(tmp_path, [0, 37, 12, 37]))["pingpongs"] == 0


def test_pingpong_needs_its_four_changes_within_six_decisions(tmp_path):
    # the four entries span 6 decisions (indices 0..6), one more than the 6-decision window allows
    assert score(_maps_run(tmp_path, [0, 0, 37, 37, 0, 0, 37, 37]))["pingpongs"] == 0


def test_skipped_share_counts_decisions_with_a_skipped_action(tmp_path):
    trace = [
        _trace(1, [{"do": "walk_to", "args": {"x": 1}, "wake": "arrived"}]),
        _trace(2, [{"do": "walk_to", "args": {"x": 2}, "wake": "arrived"}, {"do": "use", "args": {}, "wake": "skipped"}]),
        _trace(3, [{"do": "step", "args": {"dir": "UP"}, "wake": "arrived"}]),
        _trace(4),  # old-path row, no actions: never skipped
    ]
    truth = [_truth(s) for s in range(1, 5)]
    assert score(_write(tmp_path / "run", trace, truth))["skipped_share"] == pytest.approx(0.25)


def test_identical_action_lists_in_a_row_count_as_repeats(tmp_path):
    lists = [[{"do": "walk_to", "args": {"x": 1}}], [{"do": "walk_to", "args": {"x": 1}}],
             [{"do": "walk_to", "args": {"x": 2}}], [{"do": "walk_to", "args": {"x": 2}}]]
    trace = [_trace(s, actions) for s, actions in enumerate(lists, start=1)]
    truth = [_truth(s) for s in range(1, 5)]
    assert score(_write(tmp_path / "run", trace, truth))["repeated"] == 2


def test_plan_closed_counts_the_closures_announced_on_the_states_when_reflect_dropped_the_done_steps(tmp_path):
    calls = [{"role": "decide", "user": "Done: g1 (you left a1)\nDone: g2 (you reached a new place)"}, {"role": "decide", "user": "Done: g1 (you left a1)"}, {"role": "reflect", "user": "Done: g9 (x)"}]
    plan = {"steps": [{"id": "g3", "status": "doing"}]}
    assert score(_write(tmp_path / "run", [_trace(1)], [_truth(1)], calls, plan=plan))["plan_closed"] == 2


def test_plan_closed_counts_steps_with_status_done(tmp_path):
    plan = {"steps": [{"id": "g1", "status": "done"}, {"id": "g2", "status": "doing"}, {"id": "g3", "status": "done"}]}
    trace = [_trace(1)]
    assert score(_write(tmp_path / "run", trace, [_truth(1)], plan=plan))["plan_closed"] == 2


def _row(**overrides):
    row = {"run": "r", "decisions": 20, "oak": True, "invalid": 0, "pingpongs": 0, "skipped_share": 0.1, "plan_closed": 1}
    row.update(overrides)
    return row


def test_gate_passes_when_every_check_holds():
    passed, checks = gate([_row(oak=True)], [_row(oak=True, run="f")])
    assert passed
    assert all(ok for _, ok, _ in checks)


@pytest.mark.parametrize("free_override, failing", [
    ({"oak": False}, "oak"),
    ({"invalid": 3}, "invalid"),
    ({"pingpongs": 3, "decisions": 20}, "pingpong"),
    ({"skipped_share": 0.5}, "skipped"),
    ({"plan_closed": 0}, "plan_closed"),
])
def test_gate_names_the_failing_check(free_override, failing):
    old = [_row(oak=True, invalid=1)]
    passed, checks = gate(old, [_row(run="f", **{"oak": True, **free_override})])
    assert not passed
    assert [name for name, ok, _ in checks if not ok] == [failing]


def test_gate_fails_without_runs_on_both_arms():
    passed, checks = gate([], [_row()])
    assert not passed
    assert checks[0][0] == "runs present"


def test_oak_counts_only_when_oaks_sprite_is_on_screen_not_for_walking_into_his_lab(tmp_path):
    lab_only = [_truth(1, map_id=40, text_box=True)]
    met = [{**_truth(1, map_id=0), "sprites": [{"slot": 1, "picture": 3, "y": 60, "x": 64}]}]
    assert not score(_write(tmp_path / "lab", [_trace(1)], lab_only))["oak"] and score(_write(tmp_path / "met", [_trace(1)], met))["oak"]
