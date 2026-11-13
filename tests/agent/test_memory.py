import json

from agent.memory import OUTCOME_CAP, Looks, Memory, normalize_kind


def test_looks_load_deduplicates_and_reports_mixed_evidence(tmp_path):
    path = tmp_path / "looks.jsonl"
    row = {"id": "a|r|room@1,2|wall", "look": "a", "label": "wall", "run": "r", "place": "room", "cell": [1, 2], "step": 2}
    path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n", encoding="utf-8")
    looks = Looks(path, "next")
    assert looks.says("a") == "wall" and len(looks.rows) == 1
    looks.add("a", "wall", "room", (1, 2), 3)
    assert len(path.read_text(encoding="utf-8").splitlines()) == 3
    looks.add("a", "floor", "room", (2, 2), 4)
    assert looks.says("a") == "mixed" and looks.says("missing") is None


def test_looks_outcomes_count_directional_rows_without_changing_says(tmp_path):
    looks = Looks(tmp_path / "looks.jsonl", "run")
    looks.add("a", "wall", "room", (1, 2), 1)
    looks.add("a", "UP:blocked", "room", (1, 2), 2)
    looks.add("a", "UP:blocked", "room", (1, 2), 3)
    looks.add("a", "UP:carried:2", "room", (1, 2), 4)
    assert dict(looks.outcomes("a", "UP")) == {"blocked": 2, "carried:2": 1}
    assert looks.outcomes("a", "DOWN") == {}
    assert looks.says("a") == "wall"


def test_looks_outcome_counts_reload_old_format_rows_once_and_new_rows_by_n(tmp_path):
    path = tmp_path / "looks.jsonl"
    old = {"id": "a|old|room@1,2|UP:blocked|5|0", "look": "a", "label": "UP:blocked", "run": "old", "place": "room", "cell": [1, 2], "step": 5}
    path.write_text(json.dumps(old) + "\n", encoding="utf-8")
    looks = Looks(path, "run")
    looks.add("a", "UP:blocked", "room", (1, 2), 6)
    looks.add("a", "UP:blocked", "room", (1, 2), 7)
    assert dict(looks.outcomes("a", "UP")) == {"blocked": 3}
    assert dict(Looks(path, "run").outcomes("a", "UP")) == {"blocked": 3}


def test_looks_direction_presses_stop_writing_at_outcome_cap(tmp_path):
    path = tmp_path / "looks.jsonl"; looks = Looks(path, "run")
    for step in range(30): looks.add("a", "RIGHT:blocked", "room", (1, 2), step)
    assert len(path.read_text(encoding="utf-8").splitlines()) <= OUTCOME_CAP
    assert dict(looks.outcomes("a", "RIGHT")) == {"blocked": OUTCOME_CAP}
    assert dict(Looks(path, "run").outcomes("a", "RIGHT")) == {"blocked": OUTCOME_CAP}


def test_looks_carry_look_is_set_by_a_carried_label_and_survives_reload(tmp_path):
    path = tmp_path / "looks.jsonl"; looks = Looks(path, "run")
    looks.add("a", "wall", "room", (1, 2), 1)
    assert "a" not in looks.carry_looks
    looks.add("a", "DOWN:carried:2", "room", (1, 2), 2)
    assert "a" in looks.carry_looks and "b" not in looks.carry_looks
    assert "a" in Looks(path, "next").carry_looks


def test_normalize_kind_folds_spaces_and_ui():
    from agent.memory import normalize_kind
    assert normalize_kind("dialogue box") == "dialogue_box"
    assert normalize_kind("Menu Items") == "menu_item"
    assert normalize_kind("ui") == "ui_element"
    assert normalize_kind("exit: door") == "exit"


def test_pooled_outcomes_are_summed_once_until_a_new_row_arrives(tmp_path):
    looks = Looks(tmp_path / "l.jsonl", run="r")
    for i, look in enumerate("ABC"): looks.add(look, "UP:blocked", "room", (i, 0), i)
    looks.link("A", "B", "room", (0, 0), 3); looks.link("B", "C", "room", (1, 0), 4)
    first = looks.outcomes("C", "UP")
    assert dict(first) == {"blocked": 3} and looks.outcomes("A", "UP") is first  # one group, one sum
    looks.add("B", "UP:moved", "room", (1, 0), 5)
    assert dict(looks.outcomes("A", "UP")) == {"blocked": 3, "moved": 1}


def test_linked_looks_pool_outcomes_and_carry_and_survive_reload(tmp_path):
    path = tmp_path / "l.jsonl"; looks = Looks(path, run="r")
    looks.add("A", "RIGHT:blocked", "room", (1, 2), 1)
    looks.add("A", "RIGHT:blocked", "room", (1, 2), 2)
    looks.add("B", "UP:carried:2", "room", (3, 4), 3)
    assert not looks.outcomes("B", "RIGHT") and "A" not in looks.carry_looks
    looks.link("A", "B", "room", (1, 2), 4)
    assert dict(looks.outcomes("B", "RIGHT")) == {"blocked": 2} and "A" in looks.carry_looks
    assert looks.link("B", "A", "room", (1, 2), 5) is None and looks.link("A", "B", "room", (1, 2), 6) is None
    assert sum('"same"' in line for line in path.read_text(encoding="utf-8").splitlines()) == 1
    reloaded = Looks(path, run="next")
    assert dict(reloaded.outcomes("B", "RIGHT")) == {"blocked": 2} and "A" in reloaded.carry_looks


def test_memory_rows_read_back_the_jsonl_stores_a_run_wrote_and_skip_damaged_lines(tmp_path):
    rows = [json.dumps({"id": "a", "v": 1}), "not json", json.dumps({"id": "a", "v": 2}), json.dumps({"v": 3})]
    (tmp_path / "places.jsonl").write_text("\n".join(rows), encoding="utf-8")
    mem = Memory(tmp_path)
    assert mem.rows("places") == [{"id": "a", "v": 2}] and mem.get("places", "a")["v"] == 2 and mem.rows("tiles") == []


def test_normalize_kind_folds_spaces_and_ui_alias_forms():
    assert normalize_kind("doorway") == "door" and normalize_kind("Menu Items") == "menu_item"
