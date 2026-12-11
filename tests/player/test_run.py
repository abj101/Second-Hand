from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

import bench.run as bench
from player import act, run
from player.decide import Decision
from player.journal import Journal
from scripts.watch_run import RunState
from tests.agent.fakes import StubModel
from tests.player.screens import view


def fake(monkeypatch, n=40, cells=None):
    """play() on a scripted world: every press advances one view up the screen; the settle and the senses read the script. `cells`: the same screen cells in every view."""
    views, at = [view(pos=(0, -i), cells=cells) for i in range(n)], [0]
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
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=2, note="go", dir="UP", n=1, expect="view_scrolled"), reply(kind="indoors", looks_like="a room"), reply(do=2, note="again", dir="UP", n=1, expect="no_change")])  # 2: step; the place is looked at again once the step shows new cells
    model.step = 0
    out = run.play(env, model, tmp_path / "v2_x", goal="Leave the house.", decisions=2)
    state = RunState(tmp_path / "v2_x").state(0)
    assert out["decisions"] == 2 and [r["step"] for r in state["rows"]] == [1, 2]
    row = state["rows"][0]
    assert set(row) >= {"step", "screen", "place", "tile", "frame", "choice", "outcome", "calls", "ms"} and set(row["choice"]) == {"verb", "target", "why", "text"}
    assert (tmp_path / "v2_x" / row["frame"]).exists() and set(state["presses"]) == {"1", "2"}
    assert state["notebook"]["focus"] and state["notebook"]["notes"] and state["tiles"]


def test_a_headless_run_publishes_the_live_frame_the_viewer_streams(tmp_path, monkeypatch):
    from scripts.watch_run import read_live_frame
    env, heard = fake(monkeypatch), []
    env.listen = heard.append
    press = env.press
    def emitting(key, frames=8, on_frame=None):
        press(key)
        for fn in heard: fn(Image.new("RGB", (160, 144), (9, 9, 9)), 7)
    env.press = emitting
    monkeypatch.setattr(run, "PyBoyEnv", SimpleNamespace)  # the fake counts as the headless emulator
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=2, note="go", dir="UP", n=1, expect="view_scrolled")]); model.step = 0
    run.play(env, model, tmp_path / "v2_live", goal="g", decisions=1)
    header, _ = read_live_frame(tmp_path / "v2_live")
    assert header["frame_seq"] == 7


def test_three_invalid_replies_in_a_row_end_the_run_with_the_reason_and_progress_is_printed(tmp_path, monkeypatch, capsys):
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room")] + [reply(do=99, note="", expect="no_change")] * 6); model.step = 0
    out = run.play(env, model, tmp_path / "v2_z", goal="g", decisions=10, progress="seed 1 (1/1): ")
    assert out["decisions"] == 3 and "invalid" in out["stop"]
    assert capsys.readouterr().err.splitlines()[-1] == "progress seed 1 (1/1): decision 3/10 (30%)"


def test_runner_refuses_to_start_when_the_gpu_is_busy(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run, "gpu_used_mb", lambda: 5800)
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    assert run.main(["--boot", "--run", "v2_busy"]) == 2
    assert "5800" in capsys.readouterr().err and not (tmp_path / "v2_busy").exists()


def test_a_hosted_model_starts_even_when_the_gpu_is_busy(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "gpu_used_mb", lambda: 5800)
    monkeypatch.setattr(run, "open_model", lambda tag, folder: (_ for _ in ()).throw(SystemExit(7)))
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    with pytest.raises(SystemExit) as stop: run.main(["--boot", "--run", "v2_hosted", "--model", "openai/gpt-4o-mini"])
    assert stop.value.code == 7  # got past the GPU guard to opening the model


def test_gpu_reading_ignores_our_own_warm_model_but_not_others(monkeypatch):
    def fake_run(outs):
        return lambda cmd, **k: type("R", (), {"stdout": outs[cmd[0]]})()
    ps = "NAME ID SIZE PROCESSOR\n{} dc35 362 MB 100% GPU\n"
    monkeypatch.setattr(run.subprocess, "run", fake_run({"nvidia-smi": "5983\n", "ollama": ps.format(run.MODEL)}))
    assert run.gpu_used_mb() <= run.GPU_LIMIT_MB
    monkeypatch.setattr(run.subprocess, "run", fake_run({"nvidia-smi": "5983\n", "ollama": ps.format("llama3:8b")}))
    assert run.gpu_used_mb() == 5983


def test_gpu_reading_is_zero_where_there_is_no_nvidia_smi(monkeypatch):
    def missing(cmd, **k): raise FileNotFoundError(cmd[0])
    monkeypatch.setattr(run.subprocess, "run", missing)
    assert run.gpu_used_mb() == 0


def test_p1_bench_episode_copies_the_looks_store_and_stops_on_success(tmp_path, monkeypatch):
    runs = tmp_path / "runs"; (runs / "looks").mkdir(parents=True); (runs / "looks" / "pokemon_red.v2.jsonl").write_text("shared\n")
    monkeypatch.setenv("AVATAR_RUNS", str(runs))
    scenario = bench.BY_ID["s1_bedroom"]
    monkeypatch.setattr(run, "open_model", lambda tag, folder: SimpleNamespace(step=0))
    monkeypatch.setattr("agent.env_pyboy.PyBoyEnv", lambda state=None: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr("scripts.truth_pokered.read", lambda env: {"map": 37, "y": 5})
    seen = {}
    def play(env, model, folder, *, goal, decisions, on_decision, progress=""):
        seen.update(folder=folder, goal=goal, decisions=decisions, stopped=on_decision(3, {}))
        (folder / "looks.jsonl").open("a").write("episode\n")
        return {"decisions": 3}
    monkeypatch.setattr(run, "play", play)
    result = bench.p1_episode(scenario, 1, tmp_path / "out", "m")
    assert bench.p1_episode(scenario, 1, tmp_path / "out", "m", "p1c")["arm"] == "p1c"
    assert result["success"] and result["decisions"] == 3 and seen["stopped"] and seen["decisions"] == scenario.max_decisions and seen["goal"] == scenario.goal
    assert (seen["folder"] / "looks.jsonl").read_text() == "shared\nepisode\n"
    assert (runs / "looks" / "pokemon_red.v2.jsonl").read_text() == "shared\n"


def stub_letters(hard=True, fill=()):
    return SimpleNamespace(confident=lambda: {}, learn=lambda *a, **k: 0, blanks=lambda grid: (list(fill), hard), lines=defaultdict(set), votes=[], vote=lambda *a, **k: None)


def test_a_read_text_call_that_taught_no_letter_is_not_repeated_for_the_same_unknown_glyphs(monkeypatch):
    asked = []
    monkeypatch.setattr(run.teacher, "read_text", lambda model, frame: asked.append(1) or "HELLO")
    s = SimpleNamespace(unread=[], fruitless=set(), step=1, letters=stub_letters())
    for _ in range(3):
        s.unread.append((None, [], frozenset({"g1"}))); run._teach(s, None)
    assert len(asked) == 1  # taught nothing the first time, so the same glyph set is not sent again
    s.unread.append((None, [], frozenset({"g2"}))); run._teach(s, None)
    assert len(asked) == 2


def test_a_blank_line_goes_to_fill_blank_with_no_image_and_votes_the_glyph_once_per_line(monkeypatch):
    votes, sent = [], []
    monkeypatch.setattr(run.teacher, "fill_blank", lambda model, line, n: sent.append((line, n)) or ["'s", "T"][:n])
    monkeypatch.setattr(run.teacher, "read_text", lambda *a: sent.append("image") or "")
    letters = stub_letters(hard=False, fill=[("LET_ GO_", ["g1", "g2"])])
    letters.vote = lambda g, c, **k: votes.append((g, c, k["line"]))
    s = SimpleNamespace(unread=[(None, [], frozenset({"g1"}))], fruitless=set(), step=1, letters=letters)
    run._teach(s, None)
    assert sent == [("LET_ GO_", 2)] and votes == [("g1", "'s", "LET_ GO_"), ("g2", "T", "LET_ GO_")]  # the 2-character tile votes as a token; no image went out
    letters.lines.update({"g1": {"LET_ GO_"}, "g2": {"LET_ GO_"}})
    s.unread.append((None, [], frozenset({"g1"}))); run._teach(s, None)
    assert len(sent) == 1  # the same line is not asked twice


def test_run_agent_writes_truth_and_checkpoints(tmp_path, monkeypatch):
    from scripts import run_agent
    saved = []
    env = SimpleNamespace(close=lambda: None, save=lambda path: saved.append(path) or open(path, "w").close())
    def play(env, model, folder, goal, decisions, on_decision, progress="", quests=False, see=False, game=""):
        for n in range(1, decisions + 1): on_decision(n, {})
        return {"decisions": decisions}
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    for name, value in (("gpu_used_mb", lambda: 0), ("open_model", lambda tag, folder: None), ("find_rom", lambda: "rom"), ("PyBoyEnv", lambda *a, **k: env), ("play", play), ("_boot", lambda env: None)):
        monkeypatch.setattr(run, name, value)
    monkeypatch.setattr(run_agent, "read", lambda env: {"map": 38, "x": 3})
    assert run_agent.main(["--boot", "--run", "v2_t", "--decisions", "7"]) == 0
    folder = tmp_path / "v2_t"
    rows = [json.loads(l) for l in (folder / "truth.jsonl").read_text().splitlines()]
    assert [r["step"] for r in rows] == list(range(1, 8)) and rows[0]["map"] == 38
    assert [p.parent.name for p in map(Path, saved)] == ["000005"] and (folder / "checkpoint" / "000005" / "pyboy.state").exists()


def orders(monkeypatch, tmp_path, wakes, menu_at=(), n=5):
    """play() with scripted wakes: step 1 asks the decider for a destination; later steps continue it unless a rule asks again. Returns (verbs, model)."""
    env = fake(monkeypatch)
    dest = lambda: run.card.Option(1, "place", "go to X", run.card.Dest("place", "a1", name="X"), "measured")
    pick = lambda: run.card.Option(1, "pick", 'pick "FIGHT"', {"row": 0, "col": 0, "text": "FIGHT"}, "game")
    monkeypatch.setattr(run.card, "options", lambda s: [pick() if s.step in menu_at else dest()])
    monkeypatch.setattr(run.card, "kind", lambda s: "menu" if s.step in menu_at else "world")
    monkeypatch.setattr(run.act, "carry_out", lambda env, s, option, keys=(), cell=None, args=None: run.act.Wake(wakes.pop(0)))
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room")] + [reply(do=1, note="go")] * 5); model.step = 0
    run.play(env, model, tmp_path / "v3_o", goal="g", decisions=n)
    return [json.loads(l)["choice"]["verb"] for l in (tmp_path / "v3_o" / "trace.jsonl").read_text().splitlines()], model


def test_a_standing_order_continues_with_no_decide_call_through_an_unknown_wake_until_arrival(tmp_path, monkeypatch):
    verbs, model = orders(monkeypatch, tmp_path, ["finished", "unknown", "finished", "arrived", "finished"])
    assert verbs == ["place", "continue", "continue", "continue", "place"] and model.calls == 2 + 2  # kinds and caption, then the decider at steps 1 and 5 only


def test_a_battle_pauses_the_order_and_it_resumes_when_the_world_is_back(tmp_path, monkeypatch):
    verbs, model = orders(monkeypatch, tmp_path, ["screen_changed", "battle_end", "arrived", "finished"], menu_at=(2,), n=4)
    assert verbs == ["place", "pick", "continue", "place"] and model.calls == 2 + 3


def test_new_text_outside_a_battle_ends_the_order_and_the_next_decision_asks(tmp_path, monkeypatch):
    verbs, model = orders(monkeypatch, tmp_path, ["finished", "new_text", "finished"], n=3)
    assert verbs == ["place", "continue", "place"] and model.calls == 2 + 2


def test_the_place_is_asked_once_per_area_on_a_picture_and_stores_kind_and_look(tmp_path):
    from tests.player.screens import sensed
    s = sensed(tmp_path); area = s.map.areas[s.map.area]; cells = dict(area.cells)
    model = StubModel([reply(kind="indoors", looks_like="a tiled room with a bed"), reply(kind="indoors", looks_like="a tiled room")])
    s.picture = None; area.cells = dict(list(cells.items())[:run.CAPTION_CELLS - 1])
    run._place(s, model, "Pokémon Red"); assert model.calls == 0 and area.caption is None
    area.cells = cells
    run._place(s, model, "Pokémon Red"); run._place(s, model, "Pokémon Red")
    assert model.calls == 0 and area.caption is None  # no picture: not asked
    s.picture = Image.new("RGB", (480, 432))
    run._place(s, model, "Pokémon Red"); run._place(s, model, "Pokémon Red")
    assert model.calls == 1 and area.kind is None and area.caption == "a tiled room with a bed"  # one look is not enough for the kind
    area.cells = {**cells, **{(90 + i, 90): "new" for i in range(10)}}  # ten new cells: a second look
    run._place(s, model, "Pokémon Red"); assert model.calls == 2 and area.kind == "indoors"


def test_the_place_is_looked_at_again_once_it_has_grown_by_half_and_not_before(tmp_path):
    from tests.player.screens import sensed
    s = sensed(tmp_path); area = s.map.areas[s.map.area]
    model = StubModel([reply(kind="indoors", looks_like="a room", exits=[]), reply(kind="indoors", looks_like="a room", exits=[]), reply(kind="outdoors", looks_like="grass", exits=[])])
    area.kind_seen = "indoors"  # an earlier look said indoors
    s.picture = Image.new("RGB", (480, 432)); area.cells = {(i, 0): "look" for i in range(run.CAPTION_CELLS)}
    run._place(s, model, "Pokémon Red"); assert model.calls == 1 and area.looked_cells == run.CAPTION_CELLS
    area.cells = {(i, 0): "look" for i in range(run.CAPTION_CELLS * 3 // 2 - 1)}
    run._place(s, model, "Pokémon Red"); assert model.calls == 1 and area.kind == "indoors"
    area.cells = {(i, 0): "look" for i in range(run.CAPTION_CELLS * 3 // 2)}
    run._place(s, model, "Pokémon Red"); assert model.calls == 2 and area.kind == "indoors" and area.caption == "a room" and area.looked_cells == run.CAPTION_CELLS * 3 // 2
    area.cells = {(i, 0): "look" for i in range(run.CAPTION_CELLS * 9 // 4)}
    run._place(s, model, "Pokémon Red"); assert model.calls == 3 and area.kind == "indoors" and area.kind_seen == "outdoors"  # one look disagreeing does not change it


def test_the_place_is_asked_on_the_plain_screen_never_the_labelled_picture(tmp_path, monkeypatch):
    from tests.player.screens import sensed
    from player import teacher
    sent = []
    monkeypatch.setattr(teacher, "place", lambda model, image, game="": sent.append(image) or None)
    s = sensed(tmp_path); area = s.map.areas[s.map.area]; area.cells = {(i, 0): "look" for i in range(run.CAPTION_CELLS)}
    place_pic = Image.new("RGB", (480, 432)); s.picture, s.place_picture = Image.new("RGB", (160, 144)), place_pic
    run._place(s, None, "Pokémon Red")
    assert len(sent) == 1 and sent[0] is not place_pic and sent[0].size == (s.frame.width * 3, s.frame.height * 3) and list(sent[0].getdata()) == list(s.frame.convert("RGB").resize(sent[0].size).getdata())


def test_new_is_cells_areas_unread_texts_readouts_and_leads_but_not_a_repeated_or_unreadable_text(tmp_path):
    s = SimpleNamespace(texts=["Hello there!", "HELLO  there!", "????? ??? ?????", "Go north.", "Go no?"], view=SimpleNamespace(layout="open"), layouts={})
    a = {"cells": 5, "areas": {"a1"}, "texts": 0, "closed": 0, "readings": []}
    b = {"cells": 9, "areas": {"a1", "a2"}, "texts": 5, "closed": 1, "readings": ["you health 0.5"]}
    heard = set()
    assert run._cells(a, b) == 4  # ground is counted beside the story, never as it
    assert run._new(a, b, s, heard) == ["area a2", "text 'Hello there!'", "text 'Go north.'", "readout changed", "lead closed"]
    assert run._new(b, b, s, heard) == [] and run._new(a, {**a, "texts": 1}, s, heard) == []  # read before
    flip = {**a, "readings": ["you health 0.5"]}
    assert run._new(a, flip, s, heard) == [] and run._new(flip, a, s, heard) == []  # the same readout state again (a menu cursor going back and forth) is not new


def test_a_garbled_reread_of_a_heard_text_is_not_new_and_a_menu_screen_resets_nothing_but_cells_and_areas(tmp_path, monkeypatch):
    a = {"cells": 5, "areas": {"a1"}, "texts": 0, "closed": 0, "readings": []}
    s = SimpleNamespace(texts=["Hello there, little trainer!", "Hel?o the?e, litt?e trainer!", "Prof. Oak awaits you now."], view=SimpleNamespace(layout="open"), layouts={})
    b = {**a, "texts": 3}
    assert run._new(a, b, s, set()) == ["text 'Hello there, little trainer!'", "text 'Prof. Oak awaits you now.'"]  # the garbled re-read of the first box is a match
    monkeypatch.setattr(run.card, "kind", lambda s: "menu")
    on_menu = {**b, "cells": 6, "readings": ["you health 0.5"]}
    assert run._new(a, on_menu, s, set()) == [] and run._cells(a, on_menu) == 1  # text and readout on a menu screen: not progress


def test_the_floor_drops_a_menu_row_idle_twice_and_a_world_option_unchanged_three_times_whatever_was_new(tmp_path):
    from player.journal import Journal
    j = Journal(tmp_path / "j.jsonl")
    def put(key, **more): j.close(j.open(0, "x", ""), wake="finished", effects=[], outcome="", key=key, new=["text 'x'"], **more)
    put("pick box 0,0", idle=True); put("world a1", nochange=True); put("world a1", nochange=True)
    assert j.stuck() == set()
    put("pick box 0,0", idle=True); put("world a1", nochange=True)
    assert j.stuck() == {"pick box 0,0", "world a1"}  # both had something new every time: the tallies alone would never drop them


def test_a_name_given_at_start_is_kept_in_memory_self_with_its_source(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=1, note="go", expect="view_scrolled")]); model.step = 0
    out = run.play(env, model, tmp_path / "v3_n", goal="g", decisions=1, name="RED")
    self_file = tmp_path / "v3_n" / "memory" / "self.json"
    assert json.loads(self_file.read_text(encoding="utf-8")) == {"name": "RED", "from": "start"} and out["name"] == "RED"


def test_a_name_typed_at_name_entry_is_kept_and_loaded_on_resume(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    typed = run.act.Wake("screen_changed", ["screen_changes"], ["A"], typed='text field changed: now "ABC"')
    monkeypatch.setattr(run.act, "carry_out", lambda *a, **k: typed)
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=3, note="go", dir="UP", expect="view_scrolled")]); model.step = 0  # 3: use
    run.play(env, model, tmp_path / "v3_t", goal="g", decisions=1)
    assert json.loads((tmp_path / "v3_t" / "memory" / "self.json").read_text(encoding="utf-8")) == {"name": "ABC", "from": "typed"}
    resume = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=3, note="go", dir="UP", expect="view_scrolled")]); resume.step = 0
    assert run.play(fake(monkeypatch), resume, tmp_path / "v3_t", goal="g", decisions=1)["name"] == "ABC"  # the resume knows who it is


def test_a_field_typed_after_the_player_has_a_name_does_not_rename_the_player(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    typed = run.act.Wake("screen_changed", ["screen_changes"], ["A"], typed='text field changed: now "A"')  # a nickname field
    monkeypatch.setattr(run.act, "carry_out", lambda *a, **k: typed)
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=3, note="go", dir="UP", expect="view_scrolled")]); model.step = 0
    assert run.play(env, model, tmp_path / "v3_n", goal="g", decisions=1, name="RED")["name"] == "RED"


def test_without_a_name_the_player_is_unnamed_and_its_words_are_still_never_a_target(tmp_path):
    assert run.read_name(tmp_path / "nowhere") == ("", "")
    s = SimpleNamespace(typed=set())
    run.named(s, "AJSSS")
    assert s.name == "AJSSS" and s.typed == {"AJSSS"}
    run.named(s, "")
    assert s.name == "" and s.typed == {"AJSSS"}


def test_the_game_saying_the_players_name_names_the_player():
    assert run.GIVEN.search("Right! So your name is RED!").group(1) == "RED" and not run.GIVEN.search("His name is BLUE!")


def test_main_turns_the_quest_log_on_only_with_its_flag(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    for name, value in (("gpu_used_mb", lambda: 0), ("open_model", lambda tag, folder: None), ("find_rom", lambda: "rom"), ("PyBoyEnv", lambda *a, **k: SimpleNamespace(close=lambda: None)),
                        ("play", lambda *a, quests=False, **k: seen.append(quests) or {}), ("_boot", lambda env: None)):
        monkeypatch.setattr(run, name, value)
    run.main(["--boot", "--run", "q", "--decisions", "1"]); run.main(["--boot", "--run", "q", "--decisions", "1", "--quests"])
    assert seen == [False, True]


def test_main_passes_the_game_name_to_play(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    for name, value in (("gpu_used_mb", lambda: 0), ("open_model", lambda tag, folder: None), ("find_rom", lambda: "rom"), ("PyBoyEnv", lambda *a, **k: SimpleNamespace(close=lambda: None)),
                        ("play", lambda *a, game="", **k: seen.append(game) or {}), ("_boot", lambda env: None)):
        monkeypatch.setattr(run, name, value)
    run.main(["--boot", "--run", "g", "--decisions", "1"]); run.main(["--boot", "--run", "g", "--decisions", "1", "--game", "Pokemon Red"])
    assert seen == ["", "Pokemon Red"]


class KindModel:
    """Answers the kinds question with "object" for every cell it lists; every other role gets no data."""
    def __init__(self): self.roles = []
    def ask(self, system, user, images=(), schema=None, role="", **options):
        self.roles.append(role)
        if role != "kinds": return SimpleNamespace(data=None, text="")
        return SimpleNamespace(data={"items": [{"cell": c, "kind": "object"} for c in user.split("Cells: ")[1].split(". Kind")[0].split("; ")]}, text="")


def test_see_names_a_new_unnamed_cell_once_and_the_card_then_offers_the_object(tmp_path, monkeypatch):
    from player.senses import COLS, PLAYER, ROWS
    from tests.player.screens import FLOOR
    from player.looks import LookTable
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    cells[PLAYER[1]][PLAYER[0] + 1] = "OBJ"  # one unlike tile beside the player: a '+' until it is named
    texts = []
    monkeypatch.setattr(run.decide, "decide", lambda model, text, *a, **k: texts.append(text))
    model = KindModel()
    run.play(fake(monkeypatch, n=1, cells=cells), model, tmp_path / "v5", goal="g", decisions=2, see=True)
    assert model.roles.count("kinds") == 1
    assert "check the object at (" in texts[1]
    assert LookTable(tmp_path / "v5" / "looks.jsonl", "x").label("OBJ", teacher=True) == ("object", "guess")


def test_name_kinds_asks_an_unnamed_track_once_and_keeps_the_answer_on_its_track_id(tmp_path):
    from player.senses import COLS, PLAYER, ROWS
    from tests.player.screens import FLOOR, sensed
    s = sensed(tmp_path)
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    for step in range(3): s.map.see(view(cells=cells), step)
    cells[PLAYER[1]][PLAYER[0] + 2] = "SPRITE"  # a sprite two cells right of the player: track t1
    s.map.see(view(cells=cells), 3)
    model = KindModel()
    assert run._name_kinds(s, model) is True
    assert s.map.track_kind == {"t1": ["object", "guess"]} and model.roles == ["kinds"]
    assert run._name_kinds(s, model) is False and model.roles == ["kinds"]


def test_name_kinds_keeps_the_teacher_name_of_a_track_under_its_track_id_in_s_names(tmp_path):
    from player.senses import COLS, PLAYER, ROWS
    from tests.player.screens import FLOOR, sensed
    s = sensed(tmp_path)
    cells = [[FLOOR] * COLS for _ in range(ROWS)]
    for step in range(3): s.map.see(view(cells=cells), step)
    cells[PLAYER[1]][PLAYER[0] + 2] = "SPRITE"
    s.map.see(view(cells=cells), 3)
    model = KindModel()
    model.ask = lambda system, user, images=(), schema=None, role="", **options: SimpleNamespace(
        data={"items": [{"cell": c, "kind": "object", "name": "poke ball on table"} for c in user.split("Cells: ")[1].split(". Kind")[0].split("; ")]}, text="")
    assert run._name_kinds(s, model) is True
    assert s.names == {"track:t1": "poke ball on table"}


def test_see_sends_the_map_picture_on_a_world_card_only_when_the_flag_is_on(tmp_path, monkeypatch):
    from player.card import Option
    sent = []
    def spy(model, text, n_options, images=(), cell_option=None, check=None, acts=False, game=""):
        sent.append((text, len(images)))
        return None
    monkeypatch.setattr(run.decide, "decide", spy)
    monkeypatch.setattr(run.card, "options", lambda s: [Option(1, "go", "go UP 1", None, "measured")])
    for see in (False, True):
        env = fake(monkeypatch)
        run.play(env, StubModel([reply(caption="a room")]), tmp_path / f"v4_{see}", goal="g", decisions=1, see=see)
    (off_text, off_images), (on_text, on_images) = sent
    assert off_images == 0 and on_images == 1
    assert run.card.PICTURE_LINE not in off_text and run.card.PICTURE_LINE in on_text


def free_play(monkeypatch, tmp_path, actions, name, decisions=1, remember="", goal="", place_name=""):
    """play(free=True) on the scripted world, the model's list fixed by the test; card.options must never be built on this path."""
    env = fake(monkeypatch)
    monkeypatch.setattr(run.card, "options", lambda s: (_ for _ in ()).throw(AssertionError("card.options built on the free path")))
    monkeypatch.setattr(run.card, "state", lambda s, seen=False: "STATE", raising=False)
    monkeypatch.setattr(run.decide, "act_list", lambda model, text, images=(), game="": SimpleNamespace(actions=actions, note="plan", ms=5.0, remember=remember, goal=goal, place_name=place_name), raising=False)
    model = StubModel([reply(caption="a room")]); model.step = 0
    run.play(env, model, tmp_path / name, goal="g", decisions=decisions, free=True)
    return tmp_path / name


def test_a_free_decision_runs_its_actions_and_journals_each_one_and_writes_them_on_the_trace(tmp_path, monkeypatch):
    folder = free_play(monkeypatch, tmp_path, [{"do": "press", "keys": ["UP"]}, {"do": "press", "keys": ["UP"]}], "v6")
    row = json.loads((folder / "trace.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["choice"] == {"verb": "press", "target": None, "why": "plan", "text": "press UP; press UP"}
    assert row["actions"] == [{"do": "press", "args": {"keys": ["UP"]}, "wake": row["actions"][0]["wake"]}, {"do": "press", "args": {"keys": ["UP"]}, "wake": row["actions"][1]["wake"]}]
    assert row["outcome"]["wake"] == row["actions"][-1]["wake"] and json.loads((folder / "presses.jsonl").read_text())["keys"] == ["UP", "UP"]
    journal = [json.loads(l) for l in (folder / "memory" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [j["option"] for j in journal] == ["press UP", "press UP"] and all(j["note"] == "plan" and j["wake"] for j in journal)


def test_a_skipped_action_presses_nothing_and_its_reason_is_on_the_journal_line_the_next_state_reads(tmp_path, monkeypatch):
    folder = free_play(monkeypatch, tmp_path, [{"do": "walk_to", "x": 8, "y": -1}, {"do": "press", "keys": ["DOWN"]}], "v7")
    assert json.loads((folder / "presses.jsonl").read_text())["keys"] == []
    journal = Journal(folder / "memory" / "journal.jsonl")
    assert journal.entries[0]["wake"] == "skipped" and journal.entries[0]["effects"] == ["no_change"] and len(journal.entries) == 1
    assert journal.lines() == ["#1 walk_to (8,-1). Got: walk_to (8,-1): (8,-1) is off the map: x is 3 to 5, y is 3 to 5. Now at (4,4) in a1 (no way out known yet)."]  # the map is drawn before the actions run (the decision's picture)


def test_free_decisions_write_actions_instead_of_options_in_events(tmp_path, monkeypatch):
    def refused(env, s, option, keys=(), cell=None, args=None):
        s.refused_now = True  # the game refused it, so the decision is new and its event is written
        return act.Wake("finished", ["no_change"], list(keys), "refused")
    monkeypatch.setattr(run.act, "carry_out", refused)
    folder = free_play(monkeypatch, tmp_path, [{"do": "press", "keys": ["DOWN"]}], "v8")
    event = json.loads((folder / "memory" / "events.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert event["actions"] == [{"do": "press", "args": {"keys": ["DOWN"]}, "wake": "finished"}] and "options" not in event


def test_a_free_decisions_remember_is_written_to_the_run_notes_at_its_step(tmp_path, monkeypatch):
    folder = free_play(monkeypatch, tmp_path, [{"do": "press", "keys": ["UP"]}], "v9", remember="Oak is north of Pallet")
    rows = [json.loads(l) for l in (folder / "memory" / "notes.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(r["text"], r["step"]) for r in rows] == [("Oak is north of Pallet", 1)] and "place" in rows[0] and "pos" in rows[0]


def test_a_free_actor_gets_the_plain_screen_and_no_eyes_or_reviewer_call_runs(tmp_path, monkeypatch):
    env = fake(monkeypatch); got = {}
    monkeypatch.setattr(run.decide, "act_list", lambda model, text, images=(), game="": got.update(images=list(images), text=text) or Decision(do=0, note="plan", keys=[], calls=1, ms=5.0, actions=[{"do": "press", "keys": ["UP"]}]))
    model = StubModel([]); model.step = 0  # any caption, kinds, place or review call would pop from an empty list
    run.play(env, model, tmp_path / "v11", goal="g", decisions=2, free=True, see=True)
    assert len(got["images"]) == 1 and got["images"][0].size == (480, 432) and run.card.PICTURE_LINE not in got["text"]  # the unmarked screen, 3x


def test_a_free_actors_goal_and_place_name_are_kept_and_shown_on_the_next_state(tmp_path, monkeypatch):
    texts = []
    folder = free_play(monkeypatch, tmp_path, [{"do": "press", "keys": ["UP"]}], "v13", decisions=2, goal="Pick a ball on Oak's table", place_name="Oak's lab")
    m = json.loads((folder / "memory" / "map.json").read_text(encoding="utf-8"))
    assert any(a.get("label") == "Oak's lab" for a in m["areas"])
