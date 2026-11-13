from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from bench import run as bench_run
from bench.executor import BLOCKED, CUT, EVENT, MOVED, walk
from bench.scenarios import BY_ID, SCENARIOS, succeeded
from bench.vision import ARMS, Ledger


class Queued:
    """A model that returns queued reply data and records what it was asked."""
    def __init__(self, *replies, name="stub"): self.replies, self.asked, self.model = list(replies), [], name
    def ask(self, system, user, images=(), schema=None, *, role=""):
        self.asked.append({"system": system, "user": user, "images": images, "schema": schema, "role": role})
        return SimpleNamespace(data=self.replies.pop(0), ms=0)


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


def test_best_y_is_the_smallest_route1_y():
    trace = [{"map": 0, "y": 1}, {"map": 12, "y": 9}, {"map": 12, "y": 4}, {"map": 1, "y": 0}, {"map": 12, "y": 7}]
    assert bench_run.route1_best_y(trace) == 4
    assert bench_run.route1_best_y([{"map": 0, "y": 1}]) is None


def _truth(**over):
    base = {"map": 0, "x": 0, "y": 0, "party": 1, "battle": 0, "text_box": False, "screen_text": "",
            "sprites": [{"slot": 0, "picture": 1, "y": 64, "x": 64}]}
    return {**base, **over}


def _world(**over):
    base = {"facing": "DOWN", "warps": [], "signs": [], "passable": [[True] * 10 for _ in range(9)],
            "connections": {"north": None, "south": None, "west": None, "east": None}}
    return {**base, **over}


def test_options_list_warps_connections_sprites_and_buttons_last():
    truth = _truth(sprites=[{"slot": 0, "picture": 1, "y": 64, "x": 64}, {"slot": 1, "picture": 2, "y": 64, "x": 96}])
    world = _world(warps=[{"x": 1, "y": -1, "to_map": 40}], signs=[{"x": 0, "y": 2}],
                   connections={"north": None, "south": 1, "west": None, "east": None})
    options = bench_run.oracle_options(truth, world)
    assert [o["kind"] for o in options] == ["exit", "walk", "talk", "talk", "buttons"]
    assert [o["n"] for o in options] == [1, 2, 3, 4, 5]
    assert "Oak's Lab" in options[0]["text"] and "Viridian City" in options[1]["text"]
    assert options[3]["text"].startswith("read the sign")


def test_options_on_a_text_screen_offer_advance_and_menu_rows():
    dialogue = bench_run.oracle_options(_truth(text_box=True, screen_text="HELLO\nHOW ARE YOU"), _world())
    assert [o["kind"] for o in dialogue] == ["advance", "buttons"] and dialogue[0]["text"] == "advance the text (A)"
    menu = bench_run.oracle_options(_truth(screen_text="?FIGHT PkMn\nITEM RUN"), _world())
    assert [o["text"] for o in menu] == ["pick menu row 1: FIGHT PkMn", "pick menu row 2: ITEM RUN",
                                         "press buttons (give keys, up to 6)"]


def test_exit_option_steps_once_more_on_a_door_mat(monkeypatch):
    steps = []
    monkeypatch.setattr(bench_run, "emulator_step", lambda env: (lambda direction: steps.append(direction) or "moved"))
    env = SimpleNamespace(screenshot=lambda: Image.new("RGB", (4, 4), "white"))
    door = {"n": 1, "kind": "exit", "text": "x", "target": {"cell": (4, 4), "to": (4, 4)}}
    monkeypatch.setattr(bench_run, "walk", lambda step, cell, avoid=None: ("arrived", [("UP", "moved")]))
    outcome, _, crossed = bench_run.carry_out_option(env, door)
    assert steps == ["DOWN"] and crossed is None and "stepped on: DOWN" in outcome
    steps.clear()
    tall = {**door, "target": {"cell": (4, 3), "to": (4, 0)}}
    bench_run.carry_out_option(env, tall)
    assert steps == ["UP", "UP", "UP"]   # an off-screen warp: keep going toward it
    steps.clear()
    monkeypatch.setattr(bench_run, "walk", lambda step, cell, avoid=None: ("cut", [("UP", "moved")]))
    _, _, crossed = bench_run.carry_out_option(env, door)
    assert steps == [] and crossed == "DOWN"


def test_option_count_is_between_5_and_9_or_all_available():
    crowded_truth = _truth(sprites=[{"slot": 0, "picture": 1, "y": 64, "x": 64}]
                           + [{"slot": k, "picture": 2, "y": 64, "x": 64 + 16 * k} for k in (1, 2, 3)])
    crowded_world = _world(warps=[{"x": x, "y": 0, "to_map": 40} for x in range(1, 7)],
                           signs=[{"x": 0, "y": y} for y in (1, 2, 3)],
                           connections={"north": 1, "south": 1, "west": 1, "east": 1})
    crowded = bench_run.oracle_options(crowded_truth, crowded_world)
    assert len(crowded) == 9 and crowded[-1]["kind"] == "buttons" and [o["n"] for o in crowded] == list(range(1, 10))
    bare = bench_run.oracle_options(_truth(), _world())
    assert [o["kind"] for o in bare] == ["explore"] * 4 + ["buttons"]
    dialogue = bench_run.oracle_options(_truth(text_box=True, screen_text="HELLO"), _world())
    assert len(dialogue) < 5 and [o["kind"] for o in dialogue] == ["advance", "buttons"]


def test_script_picker_chooses_the_exit_to_the_next_route_map():
    options = [{"n": 1, "kind": "exit", "to": 37, "text": "x", "target": {}}, {"n": 2, "kind": "exit", "to": 255, "text": "y", "target": {}},
               {"n": 3, "kind": "walk", "to": 12, "text": "z", "target": {}}, {"n": 4, "kind": "buttons", "text": "b", "target": None}]
    script = ([38, 37, 0, 12], None)
    assert bench_run.script_pick(options, {"map": 38}, script)[0]["n"] == 1      # 2F -> 1F by the stairs
    assert bench_run.script_pick(options, {"map": 37}, script)[0]["n"] == 2      # 1F -> outside: warp to "last map"
    assert bench_run.script_pick(options, {"map": 0}, script)[0]["n"] == 3       # Pallet -> Route 1 by the connection
    assert bench_run.script_pick(options[3:], {"map": 12}, script) == (options[3], ["A"])   # route done: buttons A
    assert "os" in ARMS and ARMS["os"].model == ""


def test_ledger_flags_a_stall_after_decisions_that_changed_nothing_and_keeps_six_turns():
    ledger = Ledger("Reach the lab")
    for n in range(8): ledger.record(n, "UP", "nothing changed", False)
    assert ledger.still == 8 and len(ledger.recent) == 6
    ledger.record(9, "UP", "moved", True)
    assert ledger.still == 0 and ledger.recent[-1] == "turn 9: UP -> moved"


def test_options_arm_decides_through_the_players_decider_and_retries_once():
    options = [{"n": 1, "kind": "advance", "text": "advance the text (A)", "target": None},
               {"n": 2, "kind": "buttons", "text": "press buttons", "target": None}]
    recovered = Queued(None, {"do": 1, "note": "advance"})
    result = bench_run.decide_option(ARMS["oo_g4"], recovered, Ledger("g"), options, "card", "")
    assert result["option"] is options[0] and result["calls"] == 2 and result["keys"] == []
    assert "not a JSON object" in recovered.asked[1]["user"] and "Goal: g" in recovered.asked[0]["user"]
    failed = Queued({"do": 9, "note": "n"}, {"do": 1})
    result = bench_run.decide_option(ARMS["oo_g4"], failed, Ledger("g"), options, "card", "")
    assert result["option"] is None and len(failed.asked) == 2
    keyed = bench_run.decide_option(ARMS["oo_g4"], Queued({"do": 2, "note": "n", "keys": ["UP", "A"]}), Ledger("g"), options, "card", "")
    assert keyed["option"] is options[1] and keyed["keys"] == ["UP", "A"]


def test_only_the_frame_arm_sends_the_screenshot():
    frame = Image.new("RGB", (160, 144), "white")
    options = [{"n": 1, "kind": "buttons", "text": "press buttons", "target": None}]
    text_only, seeing = Queued({"do": 1, "note": "n"}), Queued({"do": 1, "note": "n"})
    bench_run.decide_option(ARMS["oo_g4"], text_only, Ledger("g"), options, "card", "", frame=frame)
    bench_run.decide_option(ARMS["oof_g4"], seeing, Ledger("g"), options, "card", "", frame=frame)
    assert text_only.asked[0]["images"] == [] and seeing.asked[0]["images"] == [frame]


def test_bench_refuses_a_cloud_model(tmp_path, monkeypatch):
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    with pytest.raises(SystemExit): bench_run.main(["--arms", "oo_g4", "--model", "gemma4:31b-cloud", "--tag", "t"])
    assert not (tmp_path / "m1_bench").exists()
