import json

from player.journal import Journal


def test_open_numbers_entries_from_one_and_returns_the_number(tmp_path):
    j = Journal(tmp_path / "memory" / "journal.jsonl")
    assert [j.open(step=s, option="walk up", note="") for s in (1, 2, 3)] == [1, 2, 3]
    rows = [json.loads(l) for l in (tmp_path / "memory" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["n"] for r in rows] == [1, 2, 3] and rows[0] == {"n": 1, "step": 1, "option": "walk up", "note": ""}


def test_lines_say_a_walk_stopped_next_to_its_target_and_a_step_stopped_short(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    n = j.open(step=1, option="go to (4,6)", note=""); j.close(n, wake="beside", effects=[], outcome="stopped next to the target, not on it", new=[], at="stopped next to (4,4) in a1, not on it")
    m = j.open(step=2, option="step UP 5", note=""); j.close(m, wake="stopped_short", effects=[], outcome="stopped short after 2 cells; 3 presses", new=[], at="now at (4,2) in a1 (outdoors)")
    assert j.lines() == ["#1 go to (4,6). Got: nothing new. Stopped next to (4,4) in a1, not on it.",
                         "#2 step UP 5. Got: nothing new. Stopped short after 2 cells. Now at (4,2) in a1 (outdoors)."]


def test_lines_show_got_and_cut_option_to_90_chars(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    first = j.open(step=1, option="x" * 120, note="")
    j.close(first, wake="door opened", effects=["moved", "entered"], outcome="ok")
    j.open(step=2, option="talk to Oak", note="")
    assert j.lines() == [f"#1 {'x' * 90}. Got: moved, entered (door opened).",
                         "#2 talk to Oak. Got: nothing yet."]


def test_lines_return_only_the_last_k_entries_oldest_first(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    for s in range(1, 5):
        j.open(step=s, option=f"opt{s}", note="")
    assert [line.split()[0] for line in j.lines(k=2)] == ["#3", "#4"]


def test_reload_from_disk_keeps_entries_and_continues_numbering(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    n = j.open(step=1, option="a", note="")
    j.close(n, wake="w", effects=["c"], outcome="ok")
    again = Journal(path)
    assert again.lines() == ["#1 a. Got: c (w)."]
    assert again.open(step=2, option="d", note="") == 2


def test_close_sets_wake_effects_and_outcome_on_the_entry_on_disk(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.open(step=1, option="a", note="")
    n = j.open(step=2, option="c", note="")
    j.close(n, wake="blocked", effects=[], outcome="no move")
    row = json.loads(path.read_text(encoding="utf-8").splitlines()[1])
    assert (row["wake"], row["effects"], row["outcome"]) == ("blocked", [], "no move")
    assert j.lines()[1] == "#2 c. Got:  (blocked)."


def add(j, option, key, new=(), cont=False):
    n = j.open(len(j.entries) + 1, option, ""); j.close(n, wake="finished", effects=["no_change"], outcome="", key=key, new=list(new), cont=cont)


def test_the_journal_says_what_was_new_and_how_often_nothing_was(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    for i in range(3): add(j, "go north", "k")
    add(j, "read sign", "s", ["text 'HELLO'"])
    assert j.lines() == ["#1 go north. Got: nothing new.", "#2 go north. Got: nothing new (2nd time).", "#3 go north. Got: nothing new (3rd time).", "#4 read sign. Got: new text 'HELLO'."]


def test_dead_is_true_after_a_decision_that_gave_nothing_and_false_after_one_that_did(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    assert j.dead() is False  # no entries: nothing gave nothing
    j.close(j.open(1, "a", ""), wake="finished", effects=["view_scrolled"], outcome="o", new=[])
    assert j.dead() is False  # the view moved: the decision gave something
    j.close(j.open(2, "b", ""), wake="finished", effects=["no_change"], outcome="", new=[])
    assert j.dead() is True
    j.credit(2, ["area a3"])  # a new place found by the observation after it
    assert j.dead() is False


def test_dead_is_true_after_a_skipped_decision_and_ignores_one_still_open(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    j.close(j.open(1, "a", ""), wake="skipped", effects=["place_changes"], outcome="", new=[])
    assert j.dead() is True
    j.open(2, "b", "")  # open, not closed: the last closed decision decides
    assert j.dead() is True


def test_lines_show_what_the_game_did_even_when_nothing_was_new(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    n = j.open(step=1, option="explore", note="")
    j.close(n, wake="finished", effects=[], outcome="", new=["text 'HEY'"], game="said again 'HEY' (3rd time); walked you back to (4,5), where you started")
    assert j.lines() == ["#1 explore. Got: new text. Game: said again 'HEY' (3rd time); walked you back to (4,5), where you started."]


def test_dead_is_true_when_the_same_plan_was_written_twice_and_the_second_gave_nothing_new(tmp_path):
    j = Journal(tmp_path / "j.jsonl"); done = lambda step, note, new=(): j.close(j.open(step, "walk_to (3,8)", note), wake="arrived", effects=["view_scrolled"], outcome="", new=list(new), cells=9)
    done(1, "Walk to p1."); assert j.dead() is False
    done(2, "Walk to p1."); assert j.dead() is True  # 9 cells were new, but the plan is going nowhere
    done(3, "Walk to p1.", ["text 'HI'"]); assert j.dead() is False
    done(4, "Go north."); assert j.dead() is False
