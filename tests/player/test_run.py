import json
import shutil
from types import SimpleNamespace

import pytest
from PIL import Image

import bench.run as bench
from player import run
from scripts.watch_run import RunState
from tests.agent.fakes import StubModel
from tests.player.screens import view


def fake(monkeypatch, n=40):
    """play() on a scripted world: every press advances one view up the screen; the settle and the senses read the script."""
    views, at = [view(pos=(0, -i)) for i in range(n)], [0]
    env = SimpleNamespace(listen=lambda fn: None, screenshot=lambda: Image.new("RGB", (160, 144)),
                          press=lambda key, frames=8, on_frame=None: at.__setitem__(0, min(at[0] + 1, n - 1)), close=lambda: None)
    senses = SimpleNamespace(listen=lambda *a: None, view=lambda frame: views[at[0]])
    settle = lambda e: SimpleNamespace(frame=Image.new("RGB", (160, 144)), blank_seen=False)
    for module in (run, run.act): monkeypatch.setattr(module, "wait_settled", settle)
    monkeypatch.setattr(run, "Senses", lambda: senses)
    monkeypatch.setattr(run.act, "outcome", lambda b, a, k, blank: "moved")
    return env


def reply(**data): return SimpleNamespace(data=data, ms=7.0, text="")


def test_play_writes_the_files_the_viewer_reads(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"]), reply(do=1, note="go", expect="view_scrolled"), reply(do=1, note="again", expect="no_change")])
    model.step = 0
    out = run.play(env, model, tmp_path / "v2_x", goal="Leave the house.", decisions=2)
    state = RunState(tmp_path / "v2_x").state(0)
    assert out["decisions"] == 2 and [r["step"] for r in state["rows"]] == [1, 2]
    row = state["rows"][0]
    assert set(row) >= {"step", "screen", "place", "tile", "frame", "choice", "outcome", "calls", "ms"} and set(row["choice"]) == {"verb", "target", "why", "text"}
    assert (tmp_path / "v2_x" / row["frame"]).exists() and set(state["presses"]) == {"1", "2"}
    assert state["notebook"]["focus"] and state["notebook"]["notes"] and state["tiles"]


def test_expectation_failed_when_the_expected_effect_did_not_happen(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"]), reply(do=1, note="x", expect="place_changes")]); model.step = 0
    run.play(env, model, tmp_path / "v2_y", goal="g", decisions=1)
    row = json.loads((tmp_path / "v2_y" / "trace.jsonl").read_text().splitlines()[0])
    assert row["outcome"]["wake"] == "expectation_failed" and "place_changes" not in row["outcome"]["effects"]


def test_three_invalid_replies_in_a_row_end_the_run_with_the_reason(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"])] + [reply(do=99, note="", expect="no_change")] * 6); model.step = 0
    out = run.play(env, model, tmp_path / "v2_z", goal="g", decisions=10)
    assert out["decisions"] == 3 and "invalid" in out["stop"]


def test_runner_refuses_to_start_when_the_gpu_is_busy(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run, "gpu_used_mb", lambda: 5800)
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    assert run.main(["--boot", "--run", "v2_busy"]) == 2
    assert "5800" in capsys.readouterr().err and not (tmp_path / "v2_busy").exists()


def test_p1_bench_episode_copies_the_looks_store_and_stops_on_success(tmp_path, monkeypatch):
    runs = tmp_path / "runs"; (runs / "looks").mkdir(parents=True); (runs / "looks" / "pokemon_red.v2.jsonl").write_text("shared\n")
    monkeypatch.setenv("AVATAR_RUNS", str(runs))
    scenario = bench.BY_ID["s1_bedroom"]
    monkeypatch.setattr(run, "open_model", lambda tag, folder: SimpleNamespace(step=0))
    monkeypatch.setattr("agent.env_pyboy.PyBoyEnv", lambda state=None: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr("scripts.truth_pokered.read", lambda env: {"map": 0, "y": 5})
    seen = {}
    def play(env, model, folder, *, goal, decisions, on_decision):
        seen.update(folder=folder, goal=goal, decisions=decisions, stopped=on_decision(3, {}))
        (folder / "looks.jsonl").open("a").write("episode\n")
        return {"decisions": 3}
    monkeypatch.setattr(run, "play", play)
    result = bench.p1_episode(scenario, 1, tmp_path / "out", "m")
    assert result["success"] and result["decisions"] == 3 and seen["stopped"] and seen["decisions"] == scenario.max_decisions and seen["goal"] == scenario.goal
    assert (seen["folder"] / "looks.jsonl").read_text() == "shared\nepisode\n"
    assert (runs / "looks" / "pokemon_red.v2.jsonl").read_text() == "shared\n"


def test_check_runs_only_after_three_stalled_wakes(tmp_path):
    from tests.player.screens import sensed
    s = sensed(tmp_path)
    model = StubModel([reply(agree=False, wrong="a door is north")])
    assert run._teach(s, model, SimpleNamespace(kind="no_progress"), 2) is None and model.calls == 0
    assert run._teach(s, model, SimpleNamespace(kind="no_progress"), 3) == "a door is north" and model.calls == 1
