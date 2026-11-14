from collections import defaultdict
import json
import shutil
from pathlib import Path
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
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=1, note="go", expect="view_scrolled"), reply(do=1, note="again", expect="no_change")])
    model.step = 0
    out = run.play(env, model, tmp_path / "v2_x", goal="Leave the house.", decisions=2)
    state = RunState(tmp_path / "v2_x").state(0)
    assert out["decisions"] == 2 and [r["step"] for r in state["rows"]] == [1, 2]
    row = state["rows"][0]
    assert set(row) >= {"step", "screen", "place", "tile", "frame", "choice", "outcome", "calls", "ms"} and set(row["choice"]) == {"verb", "target", "why", "text"}
    assert (tmp_path / "v2_x" / row["frame"]).exists() and set(state["presses"]) == {"1", "2"}
    assert state["notebook"]["focus"] and state["notebook"]["notes"] and state["tiles"]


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


def test_gpu_reading_ignores_our_own_warm_model_but_not_others(monkeypatch):
    def fake_run(outs):
        return lambda cmd, **k: type("R", (), {"stdout": outs[cmd[0]]})()
    ps = "NAME ID SIZE PROCESSOR\n{} dc35 362 MB 100% GPU\n"
    monkeypatch.setattr(run.subprocess, "run", fake_run({"nvidia-smi": "5983\n", "ollama": ps.format(run.MODEL)}))
    assert run.gpu_used_mb() <= run.GPU_LIMIT_MB
    monkeypatch.setattr(run.subprocess, "run", fake_run({"nvidia-smi": "5983\n", "ollama": ps.format("llama3:8b")}))
    assert run.gpu_used_mb() == 5983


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
    def play(env, model, folder, goal, decisions, on_decision, progress=""):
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
    monkeypatch.setattr(run.act, "carry_out", lambda env, s, option, keys=(), cell=None: run.act.Wake(wakes.pop(0)))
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


def test_the_caption_is_asked_once_per_area_and_only_for_areas_with_enough_cells(tmp_path):
    from tests.player.screens import sensed
    s = sensed(tmp_path); area = s.map.areas[s.map.area]; model = StubModel([reply(caption="  one two three four five six seven eight nine ten eleven twelve thirteen ")])
    cells = dict(area.cells); area.cells = dict(list(cells.items())[:run.CAPTION_CELLS - 1])
    run._caption(s, model); assert model.calls == 0 and area.caption is None
    area.cells = cells
    run._caption(s, model); run._caption(s, model)
    assert model.calls == 1 and area.caption == "one two three four five six seven eight nine ten eleven twelve"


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


def test_nothing_new_for_twelve_decisions_asks_the_reviewer_to_step_back_once_and_the_journal_keeps_the_keys(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    a = lambda: run.card.Option(1, "place", "go to X", run.card.Dest("place", "a1", (1, 1)), "measured")
    b = lambda: run.card.Option(2, "place", "go to Y", run.card.Dest("place", "a1", (2, 2)), "measured")
    monkeypatch.setattr(run.card, "options", lambda s, wide=False: [a(), b()])
    monkeypatch.setattr(run.act, "carry_out", lambda env, s, option, keys=(), cell=None: run.act.Wake("arrived"))
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room")] + [reply(do=1, note="go")] * 12 + [reply(stuck_because="X leads nowhere.", **{"try": [1]})] + [reply(do=2, note="go")] * 3); model.step = 0
    run.play(env, model, tmp_path / "v3_s", goal="g", decisions=14)
    log = [json.loads(l) for l in (tmp_path / "v3_s" / "review.jsonl").read_text().splitlines() if '"stepback"' in l]
    assert len(log) == 1 and log[0]["step"] == 13 and log[0]["dry"] == 12 and log[0]["chosen"] == ["go to Y"]
    j = [json.loads(l) for l in (tmp_path / "v3_s" / "memory" / "journal.jsonl").read_text().splitlines()]
    assert len(j) == 14 and j[0]["key"] == "place a1 ((1, 1), None)" and j[-1]["key"] == "place a1 ((2, 2), None)" and all(e["new"] == [] for e in j[:12])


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
    model = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=1, note="go", expect="view_scrolled")]); model.step = 0
    run.play(env, model, tmp_path / "v3_t", goal="g", decisions=1)
    assert json.loads((tmp_path / "v3_t" / "memory" / "self.json").read_text(encoding="utf-8")) == {"name": "ABC", "from": "typed"}
    resume = StubModel([reply(kinds=["floor"]), reply(caption="a room"), reply(do=1, note="go", expect="view_scrolled")]); resume.step = 0
    assert run.play(fake(monkeypatch), resume, tmp_path / "v3_t", goal="g", decisions=1)["name"] == "ABC"  # the resume knows who it is


def test_without_a_name_the_player_is_unnamed_and_its_words_are_still_never_a_target(tmp_path):
    assert run.read_name(tmp_path / "nowhere") == ("", "")
    s = SimpleNamespace(typed=set())
    run.named(s, "AJSSS")
    assert s.name == "AJSSS" and s.typed == {"AJSSS"}
    run.named(s, "")
    assert s.name == "" and s.typed == {"AJSSS"}
