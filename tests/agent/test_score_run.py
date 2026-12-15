import json

from scripts.score_run import behave, score


def test_score_skips_fresh_boot_intro_and_finds_milestones():
    def row(step, map, party=0, battle=0, x=0, y=0):
        return {"step": step, "map": map, "x": x, "y": y, "party": party, "battle": battle}
    rows = [
        row(1, 0),                       # misleading map 0 in the title screen
        row(2, 38, x=3, y=6),
        row(3, 37, x=7, y=1),            # house
        row(4, 40),                      # lab
        row(5, 40, party=1),             # starter
        row(6, 40, party=1, battle=2),
        row(7, 40, party=1, battle=2),
        row(8, 40, party=1),             # battle end
        row(9, 12, party=1, x=5, y=30),  # Route 1
        row(10, 12, party=1, x=5, y=11),
    ]
    assert score(rows) == {
        "house": 3, "town": "-", "lab": 4, "starter": 5, "battle": 6, "battle_end": 8,
        "route1": 9, "route1_min_y": 11, "M2": 10, "mart": "-", "parcel": "-", "M3": "-",
        "forest": "-", "pewter": "-", "badges": 0, "decisions": 10, "in_battle": 2, "whiteouts": 0, "last_new_map": 9, "last": "12 (5,11)",
    }


def test_score_finds_the_parcel_and_its_delivery():
    def row(step, map, bag=()):
        return {"step": step, "map": map, "x": 0, "y": 0, "party": 1, "battle": 0, "bag": list(bag)}
    rows = [row(1, 1), row(2, 42), row(3, 42, [0x46]), row(4, 0, [0x46]), row(5, 40, [0x46]), row(6, 40)]
    got = score(rows)
    assert (got["mart"], got["parcel"], got["M3"]) == (2, 3, 6)


def test_score_counts_a_whiteout_but_not_a_battle_run_from_and_finds_the_milestones_after_m3():
    def row(step, map, battle=0, hp=20, badges=0):
        return {"step": step, "map": map, "x": 0, "y": 0, "party": 1, "battle": battle, "hp": hp, "max_hp": 20, "badges": badges}
    rows = [row(1, 12, 1, 5), row(2, 12), row(3, 33, 1, 2), row(4, 0), row(5, 51), row(6, 2), row(7, 54, badges=1)]
    got = score(rows)
    assert (got["whiteouts"], got["forest"], got["pewter"], got["badges"], got["last_new_map"]) == (1, 5, 6, 1, 7)


def test_behave_finds_the_longest_repeat_unused_fields_and_open_reminders(tmp_path):
    def write(name, rows): (tmp_path / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    write("trace.jsonl", [{"step": i, "choice": {"text": t}} for i, t in enumerate(["explore", "check p1", "check p1", "check p1", "explore"], 1)])
    write("calls.jsonl", [{"role": "decide", "prompt_tokens": 100, "ms": 1000, "response": json.dumps({"note": "x", "goal": "find Oak"})},
                          {"role": "decide", "prompt_tokens": 300, "ms": 1000, "response": json.dumps({"note": "x"})},
                          {"role": "keep", "prompt_tokens": 50, "ms": 500, "response": "not json"}])
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "intents.json").write_text(json.dumps({"open": [{"shown": 4}, {"shown": 9}]}), encoding="utf-8")
    assert behave(tmp_path) == {"longest_repeat": "3x@2", "goal_set": 1, "place_name": 0, "reminders_open": "2 (shown 9)", "decide_tokens": 200, "model_s": 2}


def test_behave_says_dash_for_logs_a_run_does_not_have(tmp_path):
    assert set(behave(tmp_path).values()) == {"-"}
