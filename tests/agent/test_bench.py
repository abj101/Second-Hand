from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from bench import run as bench_run
from bench.executor import BLOCKED, CUT, EVENT, MOVED, walk
from bench.scenarios import BY_ID, SCENARIOS, succeeded
from bench.vision import ARMS, MARGIN, SCALE, Ledger, decide, gridded, system_prompt
from tests.agent.fakes import SavedEnv, StubModel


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


def test_oracle_card_marks_player_walls_warps_and_sprites_at_their_cells(monkeypatch):
    import scripts.truth_pokered as truth_pokered
    monkeypatch.setattr(truth_pokered, "MAP_NAMES", {0: "Pallet Town", 40: "Oak's Lab", 1: "Route 1"}, raising=False)
    passable = [[True] * 10 for _ in range(9)]
    passable[0] = [False] * 10    # a wall row above the player
    passable[4][3] = False        # a wall left of the player
    truth = {"map": 0, "x": 5, "y": 6, "party": 1, "battle": 0, "text_box": False,
             "sprites": [{"slot": 0, "picture": 1, "y": 64, "x": 64}, {"slot": 1, "picture": 2, "y": 96, "x": 48}]}
    world = {"facing": "DOWN", "warps": [{"x": 6, "y": 5, "to_map": 40}], "signs": [{"x": 5, "y": 8}],
             "connections": {"north": None, "south": 1, "east": None, "west": None}, "passable": passable, "name": "Pallet Town"}
    card = bench_run.oracle_card(truth, world)
    board = {int(line[0]): line[3:] for line in card.splitlines() if line[:1].isdigit()}
    assert board[4] == "...#@....." and board[0] == "##########" and board[3] == ".....D...."
    assert board[6] == "...PS....."   # sprite at column 3, sign at column 4 (both on row 6)
    assert "Map: Pallet Town" in card and "facing DOWN" in card and "column 5, row 3 leads to Oak's Lab" in card
    assert "south Route 1" in card and "Party: 1" in card


def test_text_only_oracle_arm_sends_no_image():
    frame = Image.new("RGB", (160, 144), "white")
    planner = Queued({"step_done": False, "steps": [], "why": "", "go": [4, 4], "press": []})
    decide(ARMS["o_q4"], planner, None, Ledger("g"), frame, "G", "", card="Map: Pallet Town.")
    assert planner.asked[0]["images"] == [] and "Map: Pallet Town." in planner.asked[0]["user"]
    seeing = Queued({"step_done": False, "steps": [], "why": "", "go": [4, 4], "press": []})
    decide(ARMS["of_q4"], seeing, None, Ledger("g"), frame, "G", "", card="Map: Pallet Town.")
    assert len(seeing.asked[0]["images"]) == 1


def test_local_only_budget_refuses_a_cloud_model(tmp_path, monkeypatch):
    import scripts.run_agent as run_agent
    booked = []
    monkeypatch.setattr(run_agent, "_ledger", lambda *args: booked.append(args))
    cloud = SimpleNamespace(model="gemma4:31b-cloud", _post=lambda p: "sent")
    with pytest.raises(run_agent.CallCap): bench_run.Budget(0).guard(cloud)
    assert cloud._post({}) == "sent" and booked == []   # refused before any request: the post was never wrapped
    local = SimpleNamespace(model="qwen3.5:4b", _post=lambda p: "ok")
    assert bench_run.Budget(0).guard(local) is local and local._post({}) == "ok" and booked == []
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit): bench_run.main(["--arms", "a3", "--max-calls", "0", "--tag", "t"])
    assert booked == [] and not (tmp_path / "runs").exists()


def test_model_flag_reaches_the_a0_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    (tmp_path / "m1_r39_boot").mkdir()
    commands = []
    monkeypatch.setattr(bench_run.subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or SimpleNamespace(returncode=0))
    assert bench_run.main(["--arms", "a0", "--scenarios", "s1_bedroom", "--max-calls", "0", "--tag", "t", "--model", "qwen3.5:9b-q4_K_M"]) == 0
    cmd = commands[0]
    assert cmd[cmd.index("--model") + 1] == "qwen3.5:9b-q4_K_M" and cmd[cmd.index("--max-calls") + 1] == "0"


def test_local_model_posts_skip_the_ledger_and_cloud_caps(tmp_path, monkeypatch, stub_runner):
    import scripts.run_agent as run_agent
    from agent.loop import Loop
    booked = []
    class Spy(Loop):
        def step(self):
            for _ in range(3): self.model._post({})
            self.step_no += 1
            return {"step": self.step_no, "place": "", "task": "", "choice": {}, "verdict": ""}
    model = StubModel([]); model._post = lambda payload: None
    stub_runner(SavedEnv, model, read=lambda env: {})
    monkeypatch.setattr(run_agent, "Loop", Spy)
    monkeypatch.setattr(run_agent, "_ledger", lambda *args: booked.append(args))
    assert run_agent.main(["--headless", "--steps", "1", "--max-calls", "0", "--model", "qwen3.5:4b", "--run", str(tmp_path / "local")]) == 0
    assert booked == []   # three local posts, no call cap and no cloud ledger
    assert run_agent.main(["--headless", "--steps", "1", "--max-calls", "2", "--model", "gemma4:31b-cloud", "--run", str(tmp_path / "cloud")]) == 3
    assert len(booked) == 2   # a cloud tag still books each post and stops at --max-calls


def test_local_a0_gets_no_call_cap_and_a_private_copy_of_the_looks_store(tmp_path, monkeypatch):
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    (tmp_path / "m1_r39_boot").mkdir()
    (tmp_path / "looks").mkdir(); (tmp_path / "looks" / "pokemon_red.jsonl").write_text('{"look": "a"}\n', encoding="utf-8")
    commands = []
    monkeypatch.setattr(bench_run.subprocess, "run", lambda cmd, **kwargs: commands.append(cmd) or SimpleNamespace(returncode=0))
    result = bench_run.baseline(BY_ID["s1_bedroom"], 1, tmp_path / "out", 0, "qwen3.5:9b-q4_K_M")
    cmd, store = commands[0], tmp_path / "out" / "a0" / "s1_bedroom-r1" / "store"
    assert cmd[cmd.index("--max-calls") + 1] == "0" and cmd[cmd.index("--store") + 1] == str(store) and result["error"] is None
    assert (store / "looks" / "pokemon_red.jsonl").read_text(encoding="utf-8") == '{"look": "a"}\n'
    (store / "looks" / "pokemon_red.jsonl").write_text("changed\n", encoding="utf-8")
    assert (tmp_path / "looks" / "pokemon_red.jsonl").read_text(encoding="utf-8") == '{"look": "a"}\n'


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


def test_options_arm_rejects_out_of_range_do_and_retries_once():
    options = [{"n": 1, "kind": "advance", "text": "advance the text (A)", "target": None},
               {"n": 2, "kind": "buttons", "text": "press buttons", "target": None}]
    recovered = Queued(None, {"do": 1, "note": "advance", "expect": "text_appears"})
    result = bench_run.decide_option(ARMS["oo_g2"], recovered, Ledger("g"), options, "card", "G", "")
    assert result["option"] is options[0] and result["calls"] == 2
    assert "Your last reply was not a JSON object" in recovered.asked[1]["user"]
    failed = Queued({"do": 9, "note": "n", "expect": "no_change"}, {"do": 1, "note": "n", "expect": "teleport"})
    result = bench_run.decide_option(ARMS["oo_g2"], failed, Ledger("g"), options, "card", "G", "")
    assert result["option"] is None and result["calls"] == 2 and len(failed.asked) == 2


def test_options_arm_sends_no_image():
    frame = Image.new("RGB", (160, 144), "white")
    options = [{"n": 1, "kind": "buttons", "text": "press buttons", "target": None}]
    text_only = Queued({"do": 1, "note": "n", "expect": "no_change"})
    bench_run.decide_option(ARMS["oo_g2"], text_only, Ledger("g"), options, "card", "G", "", frame=frame)
    assert text_only.asked[0]["images"] == []
    seeing = Queued({"do": 1, "note": "n", "expect": "no_change"})
    bench_run.decide_option(ARMS["oof_g2"], seeing, Ledger("g"), options, "card", "G", "", frame=frame)
    assert len(seeing.asked[0]["images"]) == 1 and seeing.asked[0]["images"][0] is frame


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
    assert "os" in ARMS and ARMS["os"].model == "" and ARMS["os"].options
