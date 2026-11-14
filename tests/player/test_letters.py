import json
from collections import Counter

import pytest

from player import letters
from player.letters import Letters


def grid(**rows):
    """18 rows of 20 glyphs from strings: the glyph for a character is "g<char>" (r14="...", r16="..."; other rows blank)."""
    out = [[f"g{c}" for c in " " * 20] for _ in range(18)]
    for name, text in rows.items(): out[int(name[1:])] = [f"g{c}" for c in text.ljust(20)]
    return out


def two_frames(table, **rows):
    for step in (1, 2): table.learn(grid(**rows), "Hello there!", step=step)


def test_a_glyph_is_confident_after_two_agreeing_votes_and_never_with_a_disagreement(tmp_path):
    t = Letters(tmp_path / "l.jsonl")
    t.vote("a", "A", source="guess", step=1)
    assert t.char("a") is None
    t.vote("a", "A", source="guess", step=2)
    assert t.char("a") == "A"
    t.vote("a", "B", source="guess", step=3)
    assert t.char("a") is None
    rows = [json.loads(l) for l in (tmp_path / "l.jsonl").read_text().splitlines()]
    assert [r["char"] for r in rows] == ["A", "A", "B"] and rows[0].keys() >= {"glyph", "char", "source", "run", "step"}
    assert Letters(tmp_path / "l.jsonl").char("a") is None  # the file reloads into the same votes


def test_learn_aligns_a_reading_with_a_text_row_and_votes_each_position(tmp_path):
    t = Letters(tmp_path / "l.jsonl")
    cast = t.learn(grid(r14="|Hello there!      |", r16="|Bye|"), "Hello there!", step=1)
    assert cast == 9  # the 9 distinct (glyph, char) pairs of the 18 columns of the seed row 14; the line does not fit row 16
    t.learn(grid(r14="|Hello there!      |"), "Hello there!", step=2)
    assert [t.char(f"g{c}") for c in "Helo !"] == list("Helo !") and t.char("gz") is None


def test_learn_refuses_a_line_whose_length_differs_by_more_than_two(tmp_path):
    t = Letters(tmp_path / "l.jsonl")
    assert t.learn(grid(r14="|Hello there!      |"), "Hello there! and then some more", step=1) == 0  # cold start: longer than the 18 columns
    two_frames(t, r14="|Hello there!      |")
    warm = grid(r5="  tqwxyzke  ")
    assert t.learn(warm, "tqwxyzkeabcdefg", step=3) == 0 and t.learn(warm, "tqwxyzke", step=4) == 6  # blank known: the row is a candidate; unknown glyphs are pinned between known ones


def test_read_returns_known_rows_exactly_and_marks_unknown_glyphs(tmp_path):
    t = Letters()
    for c in "HI ": t.vote(f"g{c}", c, source="guess", step=1); t.vote(f"g{c}", c, source="guess", step=2)
    g = grid(r3="HI HI HI  HI", r4="HI HI HI HI HI Z", r5="ZZZZZZZZZZ", r6="")
    reading = t.read(g)
    assert reading.lines == [(3, "HI HI HI  HI"), (4, "HI HI HI HI HI ?")] and reading.text == "HI HI HI  HI\nHI HI HI HI HI ?"
    assert reading.unknown == [(4, 15)]  # row 5 (under 60% known) and the blank row 6 are dropped


def test_blank_glyph_is_learned_not_assumed(tmp_path):
    t = Letters(tmp_path / "l.jsonl")
    assert t.char("g ") is None and t.blank() is None
    two_frames(t, r14="|Hello there!      |")
    assert t.char("g ") == " " and t.blank() == "g "


def test_score_skips_steps_where_frame_and_truth_disagree_on_the_box(tmp_path, monkeypatch):
    from player import corpus, senses
    t = Letters()
    for c in "AB ": t.vote(f"g{c}", c, source="guess", step=1); t.vote(f"g{c}", c, source="guess", step=2)
    truth = {"text_box": True, "screen_text": "\n".join(["?"] * 12 + ["AB", "", "", "", "", ""])}
    shown = grid(r12="AB")
    monkeypatch.setattr(corpus, "steps", lambda run: iter([(1, "f1", truth), (2, "f2", truth)]))
    monkeypatch.setattr(senses, "glyphs", lambda frame: shown)
    monkeypatch.setattr(senses, "layout", lambda frame: "open" if frame == "f1" else "box")  # step 1: truth says box, frame shows none
    seen, pos, ok, out, bad = letters.score_pairs(t, letters.recorded("run"), "run")["recorded"]
    assert out["box_disagree"] == 1 and out["scored_steps"] == 1 and seen >= {"A", "B"} and not bad
    assert ok["checked"] == 1 and ok["exact"] == 1  # the interior "AB" of row 12, compared with RAM


def test_corpus_letters_reach_full_coverage_on_r39():
    pytest.importorskip("pyboy")
    from player import corpus
    if not (corpus.RUNS / "m1_r39_boot" / "calls.jsonl").exists(): pytest.skip("run m1_r39_boot absent")
    t = Letters()
    letters.learn_runs(t, ["m1_r39_boot"])  # ~3 s: decodes the run's perceiver images
    seen, pos, ok, out, bad = letters.score_pairs(t, letters.recorded("m1_r39_boot"), "m1_r39_boot")["recorded"]
    missing = seen - set(t.confident().values())  # J and x only appear in other runs; the corpus gate (all 8 runs) is `python -m player.letters score --corpus`
    assert len(missing) <= .1 * len(seen), sorted(missing)
    assert not bad


def test_votes_from_the_same_text_line_are_not_agreement_but_two_different_lines_are(tmp_path):
    t = Letters(tmp_path / "l.jsonl")
    assert t.vote("a", "A", source="guess", step=1, line="_BC") and not t.vote("a", "A", source="guess", step=2, line="_BC")
    assert t.char("a") is None  # asked twice about one line: still one vote
    assert t.vote("a", "A", source="guess", step=3, line="_XY") and t.char("a") == "A"
    again = Letters(tmp_path / "l.jsonl")
    assert again.char("a") == "A" and not again.vote("a", "A", source="guess", step=4, line="_BC")  # the lines survive a reload
    t.vote("p", "'s", source="guess", step=1, line="a"); t.vote("p", "'s", source="guess", step=2, line="b")
    assert t.char("p") == "'s"  # a 2-character tile is voted as one token


def test_blanks_shows_unknown_glyphs_as_underscores_and_flags_a_row_the_blanks_dominate():
    t = Letters()
    for c in "HELO ": [t.vote(f"g{c}", c, source="guess", step=s) for s in (1, 2)]
    row = [f"g{c}" for c in "HELLO"]; row[2] = "gX"
    fill, hard = t.blanks([row + ["g "] * 15])
    assert fill == [("HE_LO", ["gX"])] and not hard
    row2 = ["gX", "gY", "gZ", "gH", "gE"] + ["g "] * 15  # 3 unknown glyphs against 2 known characters
    assert t.blanks([row2]) == ([], True)


def test_a_replacement_character_never_becomes_a_letter():
    from player.letters import Letters
    table = Letters()
    for _ in range(2): table.vote("g_e", "\ufffd", source="guess", step=1)
    assert table.char("g_e") is None  # an unreadable tile stays unread, not `POK?MON` with a smashed e-acute
    for _ in range(2): table.vote("g_e", "é", source="guess", step=2)
    assert table.char("g_e") == "é"
