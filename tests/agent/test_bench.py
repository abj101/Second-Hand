from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from bench import run as bench_run
from bench.executor import BLOCKED, CUT, EVENT, MOVED, walk
from bench.scenarios import SCENARIOS, succeeded
from bench.vision import ARMS, MARGIN, SCALE, Ledger, decide, gridded, system_prompt


class Queued:
    """A model that returns queued reply data and records what it was asked."""
    def __init__(self, *replies, name="stub"): self.replies, self.asked, self.model = list(replies), [], name
    def ask(self, system, user, images=(), schema=None, *, role=""):
        self.asked.append({"system": system, "user": user, "images": images, "schema": schema, "role": role})
        return SimpleNamespace(data=self.replies.pop(0))


def grid_step(walls, events=()):
    """A step callback over a toy grid: `walls` are cells that cannot be entered, `events` cells that trigger an event."""
    pos = [4, 4]
    def step(d):
        nxt = (pos[0] + {"LEFT": -1, "RIGHT": 1}.get(d, 0), pos[1] + {"UP": -1, "DOWN": 1}.get(d, 0))
        if nxt in walls: return BLOCKED
        pos[:] = nxt
        return EVENT if nxt in events else MOVED
    step.pos = pos
    return step


def test_walk_goes_around_a_wall_it_bumps_into():
    step = grid_step(walls={(4, 3), (4, 2)})
    status, log = walk(step, (4, 1))
    assert status == "arrived" and tuple(step.pos) == (4, 1)
    assert sum(o == BLOCKED for _, o in log) == 1  # one bump, then a detour


def test_walk_stops_on_an_event_and_gives_up_after_four_bumps():
    assert walk(grid_step(walls=set(), events={(4, 3)}), (4, 0))[0] == "event"
    boxed = {(3, 4), (5, 4), (4, 3), (4, 5)}
    status, log = walk(grid_step(walls=boxed), (4, 0))
    assert status == "blocked" and len(log) == 4


def test_walk_after_an_exit_does_not_step_straight_back_through_it_and_reports_a_cut():
    step = grid_step(walls=set())
    status, log = walk(step, (6, 3), avoid="UP")
    assert status == "arrived" and log[0][0] != "UP"
    cut = lambda d: CUT
    assert walk(cut, (4, 0))[0] == "cut"


def test_bumping_into_the_target_cell_stops_beside_it():
    step = grid_step(walls={(4, 2)})
    status, log = walk(step, (4, 2))
    assert status == "beside" and tuple(step.pos) == (4, 3) and log[-1] == ("UP", BLOCKED)


def test_scenario_success_tests_read_map_party_rows_and_battle():
    assert succeeded({"map": 40}, {"map": 40}) and not succeeded({"map": 0}, {"map": 40})
    assert succeeded({"party": 1}, {"party_gt": 0}) and not succeeded({"party": 0}, {"party_gt": 0})
    assert succeeded({"map": 12, "y": 17}, {"map": 12, "y_le": 18, "or_map": 1}) and succeeded({"map": 1, "y": 30}, {"map": 12, "y_le": 18, "or_map": 1})
    assert not succeeded({"map": 12, "y": 24}, {"map": 12, "y_le": 18, "or_map": 1})
    assert succeeded({"battle": 0}, {"battle": 0}) and len({s.id for s in SCENARIOS}) == len(SCENARIOS)


def test_ledger_advances_on_step_done_replaces_remaining_steps_and_flags_a_stall():
    ledger = Ledger("Reach the lab")
    ledger.update({"step_done": False, "steps": [{"goal": "leave house", "done_when": "outside"}, {"goal": "enter lab", "done_when": "inside lab"}]})
    ledger.update({"step_done": True, "steps": []})
    assert ledger.cursor == 1 and "[done] leave house" in ledger.render() and "[current] enter lab" in ledger.render()
    ledger.update({"step_done": False, "steps": [{"goal": "go around the fence", "done_when": "past fence"}]})
    assert [s["goal"] for s in ledger.steps] == ["leave house", "go around the fence"]
    for n in range(4): ledger.record(n, "UP", "nothing changed", False)
    assert "has changed for 4 turns" in ledger.render()
    ledger.record(5, "UP", "moved", True)
    assert "has changed for" not in ledger.render()


def test_tile_arm_walks_to_the_chosen_cell_and_only_knowledge_arms_name_the_game():
    frame = Image.new("RGB", (160, 144), "white")
    planner = Queued({"screen": "world", "step_done": False, "steps": [], "why": "door", "go": [6, 1], "press": ["down", "A", "JUMP"]})
    out = decide(ARMS["a3"], planner, None, Ledger("g"), frame, "Some Game", "")
    assert out["go"] == [6, 1] and out["press"] == ["DOWN", "A"] and out["calls"] == 1
    assert "Some Game" not in planner.asked[0]["system"] and "Some Game" in system_prompt(ARMS["a3k"], "Some Game", "")
    assert planner.asked[0]["images"][0].size == (160 * SCALE + MARGIN, 144 * SCALE + MARGIN)


def test_press_arm_ignores_cells_and_actor_arm_asks_the_local_model():
    frame = Image.new("RGB", (160, 144), "white")
    press = decide(ARMS["a1"], Queued({"step_done": False, "steps": [], "why": "", "go": [1, 1], "press": ["UP"]}), None, Ledger("g"), frame, "G", "")
    assert press["go"] is None and press["press"] == ["UP"]
    planner, actor = Queued({"step_done": False, "steps": [], "why": "", "instruction": "walk to the door"}), Queued({"go": [3, 2], "press": []})
    out = decide(ARMS["a2"], planner, actor, Ledger("g"), frame, "G", "")
    assert out["go"] == [3, 2] and out["calls"] == 2 and "walk to the door" in actor.asked[0]["user"]


def test_grid_outlines_the_player_cell():
    image = gridded(Image.new("RGB", (160, 144), "white"))
    cell = 16 * SCALE
    assert image.getpixel((MARGIN + 4 * cell + 1, MARGIN + 4 * cell + cell // 2)) == (0, 90, 255)


def test_budget_books_only_cloud_requests_and_stops_at_the_cap(monkeypatch):
    import scripts.run_agent as run_agent
    booked = []
    monkeypatch.setattr(run_agent, "_ledger", lambda run, stage, cap: booked.append(run))
    budget = bench_run.Budget(2)
    cloud, local = SimpleNamespace(model="x:cloud", _post=lambda p: "ok"), SimpleNamespace(model="qwen3-vl:4b", _post=lambda p: "ok")
    budget.guard(cloud); budget.guard(local)
    assert [cloud._post({}), cloud._post({}), local._post({})] == ["ok"] * 3 and len(booked) == 2
    with pytest.raises(run_agent.CallCap): cloud._post({})


def test_executor_walks_on_the_real_emulator_and_ram_agrees():
    from agent.env_pyboy import PyBoyEnv, find_rom
    from bench.executor import emulator_step
    from scripts.truth_pokered import read
    state = Path("runs/m1_r39_boot/checkpoint/000060/pyboy.state")
    try: find_rom()
    except FileNotFoundError: pytest.skip("ROM not present")
    if not state.exists(): pytest.skip("checkpoint not present")
    env = PyBoyEnv(state=str(state))
    try:
        start = read(env)
        assert walk(emulator_step(env), (7, 2))[0] == "arrived"
        end = read(env)
        assert (end["x"] - start["x"], end["y"] - start["y"]) == (3, -2)
    finally:
        env.close()
