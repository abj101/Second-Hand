from player.history import History, progress


def test_a_state_seen_before_is_named_with_when_and_what_was_done_from_it():
    h = History()
    for step, key, did in ((10, "R", "use RIGHT"), (11, "L", "use LEFT"), (12, "R", "use RIGHT"), (13, "L", "use LEFT"), (14, "R", None)):
        h.see(step, key, f"a5 {key}"); did and h.done([did])
    lines = h.lines([])
    assert lines[0] == "Seen before: you were in this same state (a5 R) at decisions 10, 12, and nothing new came of it. What you did from here: use RIGHT x2."
    assert lines[1].startswith("You are going round a loop of 2 states")  # gemma_ledger4_1211 decisions 10-19: use RIGHT / use LEFT ten times


def test_no_loop_when_one_of_the_decisions_gave_something_new():
    h = History()
    for step, key in ((1, "A"), (2, "B"), (3, "A"), (4, "B"), (5, "A")): h.see(step, key, key)
    lines = h.lines([{"step": 2, "new": ["text 'hi'"], "wake": "text"}])
    assert lines == ["Seen before: you were in this same state (A) at decisions 1, 3, and nothing new came of it."]


def test_progress_counts_places_texts_and_cells_of_the_last_ten_decisions():
    entries = [{"step": 2, "wake": "x", "new": ["area a2"], "cells": 5}, {"step": 3, "wake": "x", "cells": 4}, {"step": 12, "wake": "x", "new": ["text 'OAK: Hey'", "said link"], "cells": 3}]
    assert progress(entries, 13) == "Progress in the last 10 decisions: 0 new places, 1 new text, 1 other changes, 7 cells explored. Last new thing: decision 12 (text 'OAK: Hey')."  # decisions 3-12: the window was one short (log analysis)
