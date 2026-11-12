"""corpus.presses re-emulates recorded windows; a fake env stands in for the emulator (no ROM)."""
import json

import pytest

from player import corpus
from tests.player.fakes import NOISE, FakeEnv

NL = chr(10)


def make_run(tmp_path, monkeypatch, end_x):
    root = tmp_path / "r"; (root / "checkpoint" / "000000").mkdir(parents=True)
    (root / "checkpoint" / "000000" / "pyboy.state").write_text("5")
    (root / "checkpoint" / "000000" / "harness.json").write_text(json.dumps({"runtime": {"state_frame_seq": 100}}))
    rows = lambda name, items: (root / name).write_text("".join(json.dumps(r) + "\n" for r in items))
    rows("presses.jsonl", [{"step": 1, "keys": ["RIGHT", "UP"], "seqs": [110, 150]}, {"step": 2, "keys": ["RIGHT"], "seqs": [300]}])
    rows("truth.jsonl", [{"step": 3, "map": 1, "x": end_x, "y": 3}])
    monkeypatch.setattr(corpus, "RUNS", tmp_path)
    corpus._DONE.pop("r", None)


def test_presses_yield_every_recorded_key_in_order_with_ram_before_and_after(tmp_path, monkeypatch):
    make_run(tmp_path, monkeypatch, end_x=7)
    got = list(corpus.presses("r", FakeEnv))
    assert [(p.step, p.key, p.ram_before["x"], p.ram_after["x"]) for p in got] == [(1, "RIGHT", 5, 6), (1, "UP", 6, 6), (2, "RIGHT", 6, 7)]
    assert len(got[0].frames) >= 24 and corpus.divergence("r") == {"windows": 1, "dropped": 0, "steps_kept": 2}


def test_presses_tag_a_window_whose_ram_position_diverges(tmp_path, monkeypatch):
    make_run(tmp_path, monkeypatch, end_x=9)
    got = list(corpus.presses("r", FakeEnv))
    assert [p.window for p in got] == ["diverged"] * 3 and not any(p.resync for p in got)
    assert corpus.divergence("r") == {"windows": 1, "dropped": 1, "steps_kept": 0}


def test_resync_marks_the_first_press_after_a_checkpoint_load_that_follows_a_diverged_window(tmp_path, monkeypatch):
    make_run(tmp_path, monkeypatch, end_x=9)
    root = tmp_path / "r"; (root / "checkpoint" / "000002").mkdir()
    (root / "checkpoint" / "000002" / "pyboy.state").write_text("5")
    (root / "checkpoint" / "000002" / "harness.json").write_text(json.dumps({"runtime": {"state_frame_seq": 100}}))
    with (root / "presses.jsonl").open("a") as f: f.write(json.dumps({"step": 3, "keys": ["RIGHT"], "seqs": [110]}) + NL)
    with (root / "truth.jsonl").open("a") as f: f.write(json.dumps({"step": 4, "map": 1, "x": 6, "y": 3}) + NL)
    got = list(corpus.presses("r", FakeEnv))
    assert [(p.step, p.window, p.resync) for p in got] == [(1, "diverged", False), (1, "diverged", False), (2, "diverged", False), (3, "faithful", True)]
    assert got[-1].ram_before["x"] == 5  # the new window started from the recorded checkpoint, not from the diverged end position


def test_steps_pair_each_recorded_frame_with_its_truth_row(tmp_path, monkeypatch):
    make_run(tmp_path, monkeypatch, end_x=7)
    (tmp_path / "r" / "frames").mkdir(); NOISE.save(tmp_path / "r" / "frames" / "000003.png"); NOISE.save(tmp_path / "r" / "frames" / "000003_after.png")
    NOISE.save(tmp_path / "r" / "frames" / "000001.png")  # no truth row for step 1
    assert [(s, row["x"]) for s, _, row in corpus.steps("r")] == [(3, 7)]


def test_corpus_replays_one_window_of_r39():
    # ROM and run required. A real window replays ~100 presses' worth of frames, hence the 'one window' bound.
    from agent.env_pyboy import find_rom
    try: find_rom()
    except FileNotFoundError: pytest.skip("no ROM")
    if not (corpus.RUNS / "m1_r39_boot" / "checkpoint" / "000005").exists(): pytest.skip("run m1_r39_boot absent")
    first = next(corpus.presses("m1_r39_boot"), None)
    assert first is not None and first.run == "m1_r39_boot" and len(first.frames) > 0


def test_a_window_ends_in_the_same_ram_alone_or_after_another_window(tmp_path):
    # Regression: one shared emulator made r29's window 150 diverge only after window 145 had run first.
    # Real emulation of three windows, hence a few seconds.
    from agent.env_pyboy import find_rom
    try: find_rom()
    except FileNotFoundError: pytest.skip("no ROM")
    run, root, scratch = "m1_r29_memory", corpus.RUNS / "m1_r29_memory", tmp_path / "settle.state"
    if not (root / "checkpoint" / "000150").exists(): pytest.skip("run m1_r29_memory absent")
    rows = {r["step"]: r for r in map(json.loads, (root / "presses.jsonl").read_text().splitlines())}
    window = lambda mark: [s for s in range(mark + 1, mark + 6) if rows.get(s, {}).get("keys")]
    attempt = lambda mark: corpus._attempt(run, corpus.PyBoyEnv, root / "checkpoint" / f"{mark:06d}", None, window(mark), rows, False, str(scratch))[0][-1].ram_after
    alone = attempt(150)
    attempt(145)
    assert attempt(150) == alone


def test_idle_ticks_before_a_press_are_its_idle_frames_and_not_the_previous_presses_frames(tmp_path, monkeypatch):
    make_run(tmp_path, monkeypatch, end_x=7)
    got = list(corpus.presses("r", FakeEnv))
    assert len(got[0].idle) == 10  # seq 100 -> 110
    assert all(len(p.idle) > 0 for p in got[1:]) and len(got[0].frames) == 48  # the idle ticks of press 2 are not appended to press 1
    assert [p.held for p in got[:2]] == [24, 24] and got[2].held == len(got[2].frames)  # a settle the next idle replays is held back; the last one is not
