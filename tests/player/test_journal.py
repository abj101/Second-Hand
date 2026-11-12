import json

from player.journal import Journal


def test_open_numbers_entries_from_one_and_returns_the_number(tmp_path):
    j = Journal(tmp_path / "memory" / "journal.jsonl")
    assert [j.open(step=s, option="walk up", note="", expect="moves") for s in (1, 2, 3)] == [1, 2, 3]
    rows = [json.loads(l) for l in (tmp_path / "memory" / "journal.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["n"] for r in rows] == [1, 2, 3] and rows[0] == {"n": 1, "step": 1, "option": "walk up", "note": "", "expect": "moves"}


def test_lines_show_expected_and_got_and_cut_option_to_90_chars(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    first = j.open(step=1, option="x" * 120, note="", expect="door opens")
    j.close(first, wake="door opened", effects=["moved", "entered"], outcome="ok")
    j.open(step=2, option="talk to Oak", note="", expect="dialog")
    assert j.lines() == [f"#1 {'x' * 90}. Expected: door opens. Got: moved, entered (door opened).",
                         "#2 talk to Oak. Expected: dialog. Got: nothing yet."]


def test_lines_return_only_the_last_k_entries_oldest_first(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    for s in range(1, 5):
        j.open(step=s, option=f"opt{s}", note="", expect="e")
    assert [line.split()[0] for line in j.lines(k=2)] == ["#3", "#4"]


def test_reload_from_disk_keeps_entries_and_continues_numbering(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    n = j.open(step=1, option="a", note="", expect="b")
    j.close(n, wake="w", effects=["c"], outcome="ok")
    again = Journal(path)
    assert again.lines() == ["#1 a. Expected: b. Got: c (w)."]
    assert again.open(step=2, option="d", note="", expect="e") == 2


def test_close_sets_wake_effects_and_outcome_on_the_entry_on_disk(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path)
    j.open(step=1, option="a", note="", expect="b")
    n = j.open(step=2, option="c", note="", expect="d")
    j.close(n, wake="blocked", effects=[], outcome="no move")
    row = json.loads(path.read_text(encoding="utf-8").splitlines()[1])
    assert (row["wake"], row["effects"], row["outcome"]) == ("blocked", [], "no move")
    assert j.lines()[1] == "#2 c. Expected: d. Got:  (blocked)."
