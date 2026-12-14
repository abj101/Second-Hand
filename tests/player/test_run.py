from collections import defaultdict
import json
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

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
    model = StubModel([reply(caption="a room"), reply(note="go", actions=[{"do": "step", "dir": "UP", "n": 1}])]); model.step = 0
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


def stub_letters(hard=True, fill=()):
    return SimpleNamespace(confident=lambda: {}, learn=lambda *a, **k: 0, blanks=lambda grid: (list(fill), hard), lines=defaultdict(set), votes=[], vote=lambda *a, **k: None)


def test_the_arrow_far_behind_the_last_word_is_no_letter(monkeypatch):
    sent = []; monkeypatch.setattr(run.teacher, "fill_blank", lambda model, line, n: sent.append((line, n)) or ["x"] * n)
    s = SimpleNamespace(unread=[(None, [], frozenset({"g1"}))], fruitless=set(), step=1, letters=stub_letters(hard=False, fill=[("HELLO       __", ["g1", "g2"]), ("D_ES IT       _", ["g3", "g1"])]))
    run._teach(s, None); assert sent == [("D_ES IT", 1)]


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


def test_new_is_cells_areas_unread_texts_and_readouts_but_not_a_repeated_or_unreadable_text(tmp_path):
    s = SimpleNamespace(texts=["Hello there!", "HELLO  there!", "????? ??? ?????", "Go north.", "Go no?"], view=SimpleNamespace(layout="open"), layouts={})
    a = {"cells": 5, "areas": {"a1"}, "texts": 0, "closed": 0, "readings": []}
    b = {"cells": 9, "areas": {"a1", "a2"}, "texts": 5, "closed": 1, "readings": ["you health 0.5"]}
    heard = set()
    assert run._cells(a, b) == 4  # ground is counted beside the story, never as it
    assert run._new(a, b, s, heard) == ["area a2", "text 'Hello there!'", "text 'Go north.'", "readout changed"]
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
    model = StubModel([reply(caption="a room"), reply(note="go", actions=[{"do": "confirm"}])]); model.step = 0
    run.play(env, model, tmp_path / "v3_t", goal="g", decisions=1, boot=True)
    assert json.loads((tmp_path / "v3_t" / "memory" / "self.json").read_text(encoding="utf-8")) == {"name": "ABC", "from": "typed"}
    resume = StubModel([reply(caption="a room"), reply(note="go", actions=[{"do": "confirm"}])]); resume.step = 0
    assert run.play(fake(monkeypatch), resume, tmp_path / "v3_t", goal="g", decisions=1)["name"] == "ABC"  # the resume knows who it is


def test_a_run_started_mid_game_does_not_take_its_first_typed_field_as_the_player_name(tmp_path, monkeypatch):
    """gemma_lab_1210 started from a saved state in Oak's lab: the nickname screen became 'You are give a nickname / to CHARMANDER'."""
    env = fake(monkeypatch)
    typed = run.act.Wake("screen_changed", ["screen_changes"], ["A"], typed='text field changed: now "AJ"')
    monkeypatch.setattr(run.act, "carry_out", lambda *a, **k: typed)
    model = StubModel([reply(caption="a room"), reply(note="go", actions=[{"do": "confirm"}])]); model.step = 0
    assert run.play(env, model, tmp_path / "v3_m", goal="g", decisions=1)["name"] == ""


def test_a_field_typed_after_the_player_has_a_name_does_not_rename_the_player(tmp_path, monkeypatch):
    env = fake(monkeypatch)
    typed = run.act.Wake("screen_changed", ["screen_changes"], ["A"], typed='text field changed: now "A"')  # a nickname field
    monkeypatch.setattr(run.act, "carry_out", lambda *a, **k: typed)
    model = StubModel([reply(caption="a room"), reply(note="go", actions=[{"do": "confirm"}])]); model.step = 0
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


def test_main_passes_the_game_name_to_play(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    for name, value in (("gpu_used_mb", lambda: 0), ("open_model", lambda tag, folder: None), ("find_rom", lambda: "rom"), ("PyBoyEnv", lambda *a, **k: SimpleNamespace(close=lambda: None)),
                        ("play", lambda *a, game="", learned=None, **k: seen.append((game, learned)) or {}), ("_boot", lambda env: None)):
        monkeypatch.setattr(run, name, value)
    run.main(["--boot", "--run", "g", "--decisions", "1"]); run.main(["--boot", "--run", "g", "--decisions", "1", "--game", "Pokemon Red"])
    assert seen == [("", tmp_path / "menus" / "game.json"), ("Pokemon Red", tmp_path / "menus" / "pokemon_red.json")]  # the learned menu ways are shared per game, by a slug of its name



def test_a_boot_run_starts_with_empty_memory(tmp_path, monkeypatch):
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path))
    old = tmp_path / "g" / "memory"; old.mkdir(parents=True); (old / "journal.jsonl").write_text("stale", encoding="utf-8")
    for name, value in (("gpu_used_mb", lambda: 0), ("open_model", lambda tag, folder: None), ("find_rom", lambda: "rom"), ("PyBoyEnv", lambda *a, **k: SimpleNamespace(close=lambda: None)),
                        ("play", lambda *a, **k: {}), ("_boot", lambda env: None)):
        monkeypatch.setattr(run, name, value)
    run.main(["--boot", "--run", "g", "--decisions", "1"])
    assert (tmp_path / "g" / "memory").is_dir() and not (old / "journal.jsonl").exists()

class KindModel:
    """Answers the kinds question with "object" for every cell it lists; every other role gets no data."""
    def __init__(self): self.roles = []
    def ask(self, system, user, images=(), schema=None, role="", **options):
        self.roles.append(role)
        if role != "kinds": return SimpleNamespace(data=None, text="")
        return SimpleNamespace(data={"items": [{"cell": c, "kind": "object"} for c in user.split("Cells: ")[1].split(". Kind")[0].split("; ")]}, text="")


def free_play(monkeypatch, tmp_path, actions, name, decisions=1, goal="", place_name="", intents=False):
    """play() on the scripted world, the model's list fixed by the test."""
    env = fake(monkeypatch)
    monkeypatch.setattr(run.card, "state", lambda s, seen=False: (s.map.ascii(now=s.step), "STATE")[1], raising=False)  # draws the map, as card.state does
    monkeypatch.setattr(run.decide, "act_list", lambda model, text, images=(), game="", brief="", **offer: SimpleNamespace(actions=actions, note="plan", ms=5.0, goal=goal, place_name=place_name, reminder=None), raising=False)
    model = StubModel([reply(caption="a room")]); model.step = 0
    run.play(env, model, tmp_path / name, goal="g", decisions=decisions, intents=intents)
    return tmp_path / name


def test_a_free_decision_runs_its_actions_and_journals_each_one_and_writes_them_on_the_trace(tmp_path, monkeypatch):
    folder = free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}, {"do": "step", "dir": "UP", "n": 1}], "v6")
    row = json.loads((folder / "trace.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert row["choice"] == {"verb": "step", "target": None, "why": "plan", "text": "step UP 1; step UP 1"}
    assert row["actions"] == [{"do": "step", "args": {"dir": "UP", "n": 1}, "wake": row["actions"][0]["wake"]}, {"do": "step", "args": {"dir": "UP", "n": 1}, "wake": row["actions"][1]["wake"]}]
    assert row["outcome"]["wake"] == row["actions"][-1]["wake"] and json.loads((folder / "presses.jsonl").read_text())["keys"] == ["UP", "UP"]
    journal = [json.loads(l) for l in (folder / "memory" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [j["option"] for j in journal] == ["step UP 1", "step UP 1"] and all(j["note"] == "plan" and j["wake"] for j in journal)


def test_a_skipped_action_presses_nothing_and_its_reason_is_on_the_journal_line_the_next_state_reads(tmp_path, monkeypatch):
    folder = free_play(monkeypatch, tmp_path, [{"do": "walk_to", "x": 8, "y": -1}, {"do": "confirm"}], "v7")
    assert json.loads((folder / "presses.jsonl").read_text())["keys"] == []
    journal = Journal(folder / "memory" / "journal.jsonl")
    assert journal.entries[0]["wake"] == "skipped" and journal.entries[0]["effects"] == ["no_change"] and len(journal.entries) == 1
    assert journal.lines() == ["#1 walk_to (8,-1). Got: walk_to (8,-1): (8,-1) is off the map: x is 3 to 5, y is 3 to 5. Now at (4,4) in a1 (no way out known yet)."]  # the map is drawn before the actions run (the decision's picture)



def test_in_a_fight_a_bar_that_moves_is_progress_even_back_to_a_value_seen_before(tmp_path, monkeypatch):
    """gemma_lab3_1210: SCRATCH took the enemy to 83% and the line said 'nothing new (4th time)'; the model left the attack that worked."""
    monkeypatch.setattr(run.card, "kind", lambda s: "menu")
    s = SimpleNamespace(texts=[], battle=True, view=SimpleNamespace(layout="box"), layouts={})
    full, hit = {"cells": 0, "areas": set(), "texts": 0, "readings": ["enemy health 1.0"]}, {"cells": 0, "areas": set(), "texts": 0, "readings": ["enemy health 0.83"]}
    heard = set()
    assert run._new(full, hit, s, heard) == ["readout changed"]
    assert run._new(hit, full, s, heard) == ["readout changed"]  # a value seen before: still a round played
    assert run._new(hit, hit, s, heard) == []  # nothing moved: no round
    covered = {**hit, "readings": ["enemy health 0.83", "you health 1.0"]}
    assert run._new(hit, covered, s, heard) == []  # a bar shown on one screen only (the move menu covers it): a screen change, not a round
    s.battle = False
    assert run._new(full, hit, s, set()) == []  # a menu out of a fight: a bar is a cursor's doing, as before


def test_steering_is_the_start_instructions_then_the_live_file_lines(tmp_path):
    assert run.steering(tmp_path, ["Do not nickname your Pokémon."]) == ["Do not nickname your Pokémon."]
    (tmp_path / run.STEER).write_text("Go north first.\n\n# a comment\n", encoding="utf-8")  # written by the user while the agent runs
    assert run.steering(tmp_path, ["Do not nickname your Pokémon."]) == ["Do not nickname your Pokémon.", "Go north first."]


def test_said_lines_drop_scrolled_rows():
    """A scrolling box repeats its last row as the next box's first: once only, packed, verbatim."""
    from player.card import said_lines
    boxes = ["OAK: It's unsafe!\nWild POKéMON live", "Wild POKéMON live\nin tall grass!", "Here are 3\nPOKéMON!"]
    assert said_lines(boxes) == ["OAK: It's unsafe! Wild POKéMON live in tall grass! Here are 3 POKéMON!"]
    assert said_lines(["a" * 60, "b" * 60], n=1) == ["b" * 60]


def test_intents_on_writes_the_reminder_files_and_the_trace_count_and_off_writes_neither(tmp_path, monkeypatch):
    on = free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "on", intents=True)
    assert json.loads((on / "memory" / "intents.json").read_text(encoding="utf-8")) == {"open": [], "notes": []}
    assert json.loads((on / "trace.jsonl").read_text(encoding="utf-8").splitlines()[0])["intents"] == {"open": 0, "due": 0}
    off = free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "off")
    assert not (off / "memory" / "intents.json").exists() and "intents" not in json.loads((off / "trace.jsonl").read_text(encoding="utf-8").splitlines()[0])


def texts_on_read(monkeypatch, line="GO TO THE SEED SHOP."):
    """Every decision hears one conversation of this decision, so the keep call runs on it."""
    def hear(self, s): s.texts.append(line); s.said.append({"at": s.step, "text": line, "speaker": "OAK", "opened_by": "facing", "faced": "person", "area": s.map.area})
    monkeypatch.setattr(run.Records, "hear", hear)


def test_a_keep_call_that_fails_does_not_stop_the_run_but_a_cancel_does(tmp_path, monkeypatch):
    from agent.model import ModelCancelled
    texts_on_read(monkeypatch)
    asked = []
    def keep_fails(model, rec, here): asked.append((rec["text"], here)); raise RuntimeError("model down")
    monkeypatch.setattr(run.keep, "ask_keep", keep_fails)
    folder = free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "kf", intents=True)
    assert asked[0][0] == "GO TO THE SEED SHOP." and json.loads((folder / "trace.jsonl").read_text(encoding="utf-8").splitlines()[0])["intents"] == {"open": 0, "due": 0}
    monkeypatch.setattr(run.keep, "ask_keep", lambda *a, **k: (_ for _ in ()).throw(ModelCancelled("stop")))
    with pytest.raises(ModelCancelled): free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "kc", intents=True)


def test_a_keep_reminder_is_added_as_a_game_intent_when_the_text_is_new(tmp_path, monkeypatch):
    texts_on_read(monkeypatch)
    added = []
    monkeypatch.setattr(run.keep, "ask_keep", lambda model, rec, here: {"kind": "errand", "when": "arrive", "on": "SEED SHOP", "then": "buy a ball", "until": {"when": "see", "on": "CLERK"}, "line": rec["text"]})
    monkeypatch.setattr(run.Intents, "add", lambda self, when, on, then, line, source, step, s, until=None: added.append((when, on, then, line, source, step, until)))
    free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "kk", intents=True)
    assert added == [("arrive", "SEED SHOP", "buy a ball", "GO TO THE SEED SHOP.", "game", 1, {"when": "see", "on": "CLERK"})]

def test_a_note_about_a_place_said_this_decision_adds_a_place_note(tmp_path, monkeypatch):
    texts_on_read(monkeypatch, "My cousin runs the BOAT SHOP in PORT GREY.")
    noted = []
    monkeypatch.setattr(run.keep, "ask_keep", lambda model, rec, here: {"kind": "note", "on": "PORT GREY", "then": "has the BOAT SHOP", "line": rec["text"]})
    monkeypatch.setattr(run.Intents, "note", lambda self, on, then, line, step, s: noted.append((on, then, line, step)))
    free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "kn", intents=True)
    assert noted == [("PORT GREY", "has the BOAT SHOP", "My cousin runs the BOAT SHOP in PORT GREY.", 1)]


def test_the_keep_call_runs_before_any_place_is_known(tmp_path, monkeypatch):
    """Text read before the first map (a fresh start on a box): 'here' is empty, nothing breaks."""
    def hear(self, s): s.texts.append("GO TO THE SEED SHOP."); s.said.append({"at": s.step, "text": "GO TO THE SEED SHOP.", "speaker": "", "opened_by": "facing", "faced": "", "area": None}); s.map.area = None
    monkeypatch.setattr(run.Records, "hear", hear)
    asked = []
    monkeypatch.setattr(run.keep, "ask_keep", lambda model, rec, here: asked.append(here))
    free_play(monkeypatch, tmp_path, [{"do": "step", "dir": "UP", "n": 1}], "nomap", intents=True)
    assert asked == [""]


def test_a_resumed_run_copies_the_recorded_run_as_it_stood_at_the_checkpoint_and_its_paths_point_at_the_new_folder(tmp_path):
    src = tmp_path / "a"; (src / "checkpoint" / "000005").mkdir(parents=True); (src / "frames").mkdir(); (src / "memory").mkdir()
    (src / "trace.jsonl").write_text("".join(json.dumps({"step": n}) + "\n" for n in range(1, 9)) + "not json\n", encoding="utf-8")
    (src / "memory" / "looks.jsonl").write_text('{"look": "x"}\n', encoding="utf-8")
    for n in (5, 6): (src / "frames" / f"{n:06d}.png").write_bytes(b"")
    run.save_player(src / "checkpoint" / "000005" / run.PLAYER, src, SimpleNamespace(env="emulator", where=src / "memory" / "map.json", shared=tmp_path / "menus.json"), (5,))
    run.copy_run(src / "checkpoint" / "000005", tmp_path / "b")
    b = tmp_path / "b"
    assert [json.loads(l)["step"] for l in (b / "trace.jsonl").read_text().splitlines()[:-1]] == [1, 2, 3, 4, 5] and (b / "memory" / "looks.jsonl").exists()
    assert [f.name for f in (b / "frames").iterdir()] == ["000005.png"] and not (b / "checkpoint").exists()
    s, loop = run.load_player(src / "checkpoint" / "000005" / run.PLAYER, b)
    assert s.env is None and s.where == b / "memory" / "map.json" and s.shared == tmp_path / "menus.json" and loop == (5,)
    with pytest.raises(SystemExit): run.copy_run(src / "checkpoint" / "000005", src)
