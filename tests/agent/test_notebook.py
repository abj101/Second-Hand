import json

import pytest

from agent.notebook import MAX_OPEN, Notebook


def notebook(tmp_path, **kwargs):
    return Notebook(tmp_path, **kwargs)


def test_text_rows_keep_place_identity_while_old_rows_keep_their_label(tmp_path):
    labels = {}
    nb = notebook(tmp_path, label=lambda ref: labels.get(ref, ref))
    nb.heard(1, "Guide", "area 5", "Welcome.", place="p5")
    labels["place:p5"] = "POKEMON Lab"
    row = nb.data["text"][0]
    assert row["place"] == "p5" and "at POKEMON Lab" in nb._text_line(row)
    assert "at old label" in nb._text_line({"key": "t0", "where": "old label", "text": "Legacy"})


def add(key, *, target=None):
    value = {"op": "add", "key": key, "text": f"Quest {key}", "why": ["t1"]}
    if target is not None: value["target"] = target
    return value


def closed_setup():
    return [add("q"), {"op": "drop", "key": "q", "reason": "No longer needed"}]


def test_status_is_optional_persisted_recent_first_and_inert_without_fields(tmp_path):
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "notebook.json").write_text('{"text": [], "quests": []}', encoding="utf-8")
    assert Notebook(legacy).data["status"] == {}
    nb = notebook(tmp_path)
    before = (nb.render(), nb.render_focus(lambda ref: str(ref)), dict(nb.data))
    nb.status([], 1)
    nb.status(None, 2)
    assert (nb.render(), nb.render_focus(lambda ref: str(ref)), nb.data) == before
    nb.status([{"name": f"M{i}", "value": i, "max": 10} for i in range(5)], 3)
    nb.status([{"name": "M2", "value": 9, "max": 10}], 4)
    nb.status([{"name": "M5", "value": 5}], 5)
    line = "Status (last seen): M2 9/10 (step 4); M4 4/10 (step 3); M3 3/10 (step 3); M1 1/10 (step 3)"
    assert line in nb.render() and line in nb.render_focus(lambda ref: str(ref))
    nb.status([{"name": "Health", "value": 56, "max": 100, "unit": "%"}], 5)
    assert "Health 56% (step 5)" in nb.render() and "Health 56% (step 5)" in nb.render_focus(lambda ref: str(ref))
    loaded = notebook(tmp_path)
    assert loaded.data["status"] == ({name: {"value": value, "max": 10, "step": step}
                                      for name, value, step in (("M0", 0, 3), ("M1", 1, 3), ("M3", 3, 3), ("M4", 4, 3), ("M2", 9, 4))}
                                     | {"M5": {"value": 5, "max": None, "step": 5}}
                                     | {"Health": {"value": 56, "max": 100, "step": 5, "unit": "%"}})


def test_status_names_differing_only_in_case_are_one_entry(tmp_path):
    nb = notebook(tmp_path)
    nb.status([{"name": "Charmander HP", "value": 10, "max": 20}], 1)
    nb.status([{"name": "CHARMANDER HP", "value": 12, "max": 20}], 2)
    assert nb.data["status"] == {"CHARMANDER HP": {"value": 12, "max": 20, "step": 2}}


CASES = [
    ("non-object", [], None, "op must be an object"),
    ("unknown-op", [], {"op": "other", "key": "q"}, "unknown op"),
    ("missing-op", [], {"key": "q"}, "missing op"),
    ("missing-key", [], {"op": "top"}, "missing key"),
    ("long-key", [], {"op": "top", "key": "q" * 41}, "key exceeds 40 characters"),
    ("add-ok", [], add("q"), None),
    ("add-key-used", closed_setup(), add("q"), "key is already used"),
    ("add-empty-text", [], {**add("q"), "text": "  "}, "text is empty"),
    ("add-empty-why", [], {**add("q"), "why": []}, None),
    ("add-unknown-why", [], {**add("q"), "why": ["missing"]}, None),
    ("add-open-cap", [add(f"q{i}") for i in range(MAX_OPEN)], add("extra"), "maximum open quests reached"),
    ("add-unresolved-target", [], {**add("q"), "target": "unknown"}, None),
    ("reopen-not-closed", [add("q")], {"op": "reopen", "key": "q", "reason": "Needed again"}, "key is not closed"),
    ("reopen-ok", closed_setup(), {"op": "reopen", "key": "q", "reason": "Needed again"}, None),
    ("done-not-open", [], {"op": "done", "key": "q", "reason": "Finished"}, "q is not a quest yet; add it first"),
    ("done-closed", closed_setup(), {"op": "done", "key": "q", "reason": "Finished"}, "q is closed (dropped at step 2); reopen it first"),
    ("done-ok", [add("q")], {"op": "done", "key": "q", "reason": "Found the archive"}, None),
    ("done-empty-reason", [add("q")], {"op": "done", "key": "q", "reason": " "}, "reason is empty"),
    ("done-tkeys-why", [add("q")], {"op": "done", "key": "q", "why": ["t1"]}, "reason is empty (a sentence, not t-keys)"),
    ("done-sentence-why", [add("q")], {"op": "done", "key": "q", "why": "The archive was found."}, None),
    ("drop-not-open", [], {"op": "drop", "key": "q", "reason": "Finished"}, "q is not a quest yet; add it first"),
    ("drop-ok", [add("q")], {"op": "drop", "key": "q", "reason": "Changed course"}, None),
    ("drop-empty-reason", [add("q")], {"op": "drop", "key": "q", "reason": " "}, "reason is empty"),
    ("top-not-open", [], {"op": "top", "key": "q"}, "q is not a quest yet; add it first"),
    ("top-ok", [add("q"), add("next")], {"op": "top", "key": "q"}, None),
    ("target-not-open", [], {"op": "target", "key": "q", "target": "place:room"}, "q is not a quest yet; add it first"),
    ("target-missing", [add("q")], {"op": "target", "key": "q"}, "target is missing"),
    ("target-unresolved", [add("q")], {"op": "target", "key": "q", "target": "unknown"}, 'target "unknown" matches no known place or thing; no known places or things yet'),
    ("target-ok", [add("q")], {"op": "target", "key": "q", "target": "place:room"}, None),
    ("target-outside-kind", [add("q")], {"op": "target", "key": "q", "target": "exit:door"}, 'target "exit:door" matches no known place or thing; no known places or things yet'),
    ("target-kind-may-change", [add("q", target="place:room")], {"op": "target", "key": "q", "target": "thing:guide"}, None),
]


@pytest.mark.parametrize("name,setup,candidate,error", CASES, ids=[row[0] for row in CASES])
def test_op_validation_table_folds_only_successful_ops(tmp_path, name, setup, candidate, error):
    resolve = lambda value: value if isinstance(value, str) and value.startswith(("place:", "thing:")) else None
    nb = notebook(tmp_path / "actual", ref=resolve)
    expected = notebook(tmp_path / "expected", ref=resolve)
    for current in (nb, expected): current.heard(1, "Guide", "Hall", "Take the silver key.")
    if setup:
        assert all(row["result"] == "ok" for row in nb.apply_ops(setup, 2))
        assert all(row["result"] == "ok" for row in expected.apply_ops(setup, 2))

    result = nb.apply_ops([candidate], 3)
    if error is None:
        assert result == [{"op": candidate["op"], "key": candidate["key"], "result": "ok"}]
        assert expected.apply_ops([candidate], 3)[0]["result"] == "ok"
    else:
        assert result[0]["result"] == f"error: {error}"
    assert {key: nb.data[key] for key in ("text", "quests")} == {
        key: expected.data[key] for key in ("text", "quests")
    }


def test_drop_then_add_at_open_cap_in_one_reply(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    nb.heard(1, None, "Hall", "A door opens.")
    setup = [add(f"q{i}") for i in range(MAX_OPEN)]
    assert all(row["result"] == "ok" for row in nb.apply_ops(setup, 2))

    result = nb.apply_ops([{"op": "drop", "key": "q0", "reason": "Found another route"}, add("replacement")], 3)

    assert [row["result"] for row in result] == ["ok", "ok"]
    assert nb.focus == "q1"
    assert next(q for q in nb.data["quests"] if q["key"] == "replacement")["status"] == "open"


@pytest.mark.parametrize("op,status", [("done", "done"), ("drop", "dropped")])
def test_done_and_drop_use_sentence_why_as_reason(tmp_path, op, status):
    nb = notebook(tmp_path)
    nb.heard(1, None, "Hall", "A clue.")
    nb.apply_ops([add("q")], 2)

    result = nb.apply_ops([{"op": op, "key": "q", "why": "Found another way forward."}], 3)

    assert result[0]["result"] == "ok"
    assert nb.data["quests"][0]["status"] == status
    assert nb.data["quests"][0]["reason"] == "Found another way forward."


def test_add_rejects_objective_shaped_quest_keys(tmp_path):
    nb = notebook(tmp_path)

    assert nb.apply_ops([add("o5")], 1)[0]["result"] == (
        "error: quest keys cannot look like objective keys (oN); use op objective for an objective, or a qN key for a quest"
    )


@pytest.mark.parametrize("open_keys, expected", [
    (["o1", "o3"], "for must name an open objective (open: o1, o3)"),
    ([], "for must name an open objective (none open)"),
])
def test_for_error_lists_open_objectives(tmp_path, open_keys, expected):
    nb = notebook(tmp_path)
    nb.heard(1, None, "Guide", "A clue.")
    for key in open_keys:
        nb.apply_ops([{"op": "objective", "key": key, "text": f"Goal {key}", "why": ["t1"]}], 2)

    result = nb.apply_ops([{**add("q"), "for": "missing"}], 3)

    assert result[0]["result"] == f"error: {expected}"


def test_add_resolves_legend_target_from_current_world_view(tmp_path):
    from agent.memory import Memory
    from agent.world import World

    mem = Memory(tmp_path / "memory")
    mem.upsert("places", {"id": "room", "name": "Room", "screen": "world", "state": "place",
                           "first": 1, "last": 1, "visits": 1, "edges": []})
    for ident, name, tile in (("a", "Object A", [-2, 0]), ("b", "Object B", [-1, 0]), ("c", "Object C", [0, 0])):
        mem.upsert("entities", {"id": ident, "name": name, "kind": "object", "place": "room", "tile": tile,
                               "seen": 1, "tier": "interest", "status": "remembered"})
    world = World(mem, 16)
    world.view("", "room")
    nb = notebook(tmp_path / "notebook", ref=world.ref)
    nb.heard(1, None, "Room", "Go to the third object.")

    result = nb.apply_ops([add("q", target="Thing C")], 2)

    assert result == [{"op": "add", "key": "q", "result": "ok"}]
    assert nb.data["quests"][0]["target"] == "thing:c"
    assert nb.apply_ops([add("unknown", target="Thing Z")], 3)[0]["result"] == "ok"
    assert nb.data["quests"][-1]["target"] is None


def test_bad_reply_shapes_and_ninth_op_are_saved(tmp_path):
    nb = notebook(tmp_path)
    nb.heard(1, "Guide", "Hall", "Wait here.")
    for ops, expected in ((None, "error: ops must be a list"), ([None], "error: op must be an object"),
                          ([{"op": "top", "key": f"q{i}"} for i in range(9)], "error: not applied: more than 8 ops")):
        result = nb.apply_ops(ops, 4, "preserve this reason")
        assert result[-1]["result"] == expected
        assert nb.data["last"] == {"step": 4, "why": "preserve this reason", "results": result}
        history = [json.loads(line) for line in nb.history.read_text(encoding="utf-8").splitlines()]
        assert history[-1] == {"step": 4, "op": "last", "value": nb.data["last"]}


def test_heard_uses_sequential_keys_and_preserves_game_text(tmp_path):
    nb = notebook(tmp_path)

    assert nb.heard(7, "Mira", "Old Tower", 'She said, "Leave now."') == "t1"
    assert nb.heard(8, None, "Old Tower", "  Keep every space.  ") == "t2"
    assert nb.data["text"] == [
        {"key": "t1", "step": 7, "speaker": "Mira", "where": "Old Tower", "text": 'She said, "Leave now."', "who": None},
        {"key": "t2", "step": 8, "speaker": None, "where": "Old Tower", "text": "  Keep every space.  ", "who": None},
    ]


def test_observe_closes_canonical_place_on_arrival_and_thing_only_via_heard(tmp_path):
    refs = {"Library": "place:old", "Mira": "thing:merged"}
    canon = {"place:old": "place:new", "thing:merged": "thing:mira"}
    nb = notebook(tmp_path, ref=refs.get, canon=lambda ref: canon.get(ref, ref))
    nb.heard(1, "Mira", "Library", "Meet me there.", who="thing:merged")
    assert all(row["result"] == "ok" for row in nb.apply_ops([
        add("place", target="Library"), add("person", target="Mira"), add("none"),
    ], 2))

    assert nb.observe(2, "place:hall") == []
    assert nb.observe(3, "place:old") == ["place"]
    assert nb.data["quests"][0]["status"] == "open" and nb.data["quests"][0]["target"] is None
    assert nb.data["quests"][0]["reached"] == {"step": 3, "reason": "reached", "target": "place:new"}
    assert nb.observe(4, "place:new") == []
    assert nb.heard(5, "Mira", "Library", "Here I am.", who="thing:merged") == "t2"
    assert nb.data["quests"][1]["status"] == "open"
    assert nb.data["text"][-1]["text"] == "Here I am." and nb.data["text"][-1]["who"] == "thing:mira"
    assert nb.observe(6, "place:new") == []
    assert nb.data["quests"][2]["status"] == "open"


def test_render_count_caps_cited_history_and_character_size(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    for i in range(20): nb.heard(i, "Guide", "Hall", f"Line {i}. " + "x" * 500)
    for i in range(7):
        assert all(row["result"] == "ok" for row in nb.apply_ops([
            add(f"closed{i}"), {"op": "drop", "key": f"closed{i}", "reason": f"Reason {i}"}
        ], 30 + i * 2))
    assert nb.apply_ops([add("open", target="place:hall")], 50)[0]["result"] == "ok"
    rendered = nb.render()

    assert len([q for q in nb.data["quests"] if q["status"] in ("done", "dropped")][-5:]) == 5
    assert rendered.count("Recently closed:") == 1 and '- closed0 "' not in rendered and '- closed6 "' in rendered
    assert "Held beliefs:" not in rendered and "Ruled out:" not in rendered
    assert "t1 Guide at Hall: \"Line 0. " + "x" * 500 + "\"" in rendered
    assert "t6 Guide" not in rendered and all(f"t{i} Guide" in rendered for i in range(7, 13))
    assert len(rendered) <= 4500


def test_render_shows_a_long_recent_line_whole_within_budget(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    for i in range(5): nb.heard(i, "Guide", "Hall", f"Short {i}.")
    nb.heard(5, "Guide", "Hall", "Cutscene " + "x" * 505)
    for i in range(6, 8): nb.heard(i, "Guide", "Hall", f"Short {i}.")
    rendered = nb.render()

    assert 't6 Guide at Hall: "Cutscene ' + "x" * 505 + '"' in rendered
    assert all(f"t{i} Guide" in rendered for i in range(1, 9))


def test_observe_ignores_thing_quest_until_heard_from_target(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None)
    nb.heard(1, "Mira", "Hall", "Hi.", who="thing:mira")
    assert nb.apply_ops([add("q", target="thing:mira")], 2)[0]["result"] == "ok"
    assert nb.observe(2, "place:hall") == []
    assert nb.heard(3, None, "Hall", "Hmm.") == "t2"
    assert nb.heard(3, "Guard", "Hall", "Halt.", who="thing:guard") == "t3"
    assert nb.observe(3, "place:hall") == [] and nb.data["quests"][0]["status"] == "open"

    nb.heard(4, "Mira", "Hall", "Hello.", who="thing:mira")

    assert nb.data["quests"][0]["status"] == "open"
    assert nb.data["text"][-1]["text"] == "Hello." and nb.data["text"][-1]["who"] == "thing:mira"
    assert nb.observe(4, "place:hall") == []
    assert nb.observe(5, "place:hall") == []


@pytest.mark.parametrize(("target", "name", "done_when"), [
    ("thing:person", "Mira", "target: Mira; close this quest with done when it is achieved"),
    ("thing:exit", "doorway", "you go through doorway"),
    ("thing:building", "large house", "you enter large house"),
    ("place:hall", "Hall", "you enter Hall"),
])
def test_render_focus_labels_target_and_limits_cited_text(tmp_path, target, name, done_when):
    nb = notebook(tmp_path, ref=lambda value: value, is_exit=lambda ref: ref == "thing:exit",
                  leads_to=lambda ref: ["place:inside"] if ref == "thing:building" else [])
    cited = "Find the archive. " + "x" * 220
    nb.heard(1, "Mira", "Hall", cited)
    nb.heard(2, "Guide", "Hall", "Uncited text.")
    nb.apply_ops([{**add("q", target=target), "why": ["t1"]}], 4, "Secret planner why")
    nb.note(5, "Recent note")

    rendered = nb.render_focus(lambda ref: name)
    because = rendered.split("Because:\n", 1)[1].split("\nRecent:", 1)[0].splitlines()

    expected = f"Goal: Quest q ({done_when})" if target == "thing:person" else f"Goal: Quest q (done when: {done_when})"
    assert expected in rendered
    assert len(because) == 1 and because[0] == f'Mira, step 1: "{cited}"'
    assert "Uncited text" not in rendered
    assert "Recent note" in rendered


def test_plain_thing_focus_stays_open_until_done(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value)
    key = nb.heard(0, None, "here", "Look at Mira.")
    nb.apply_ops([{**add("q", target="thing:person"), "why": [key]}], 1)

    rendered = nb.render_focus(lambda ref: "Mira")

    assert "speaks to you" not in rendered
    assert "(target: Mira; close this quest with done when it is achieved)" in rendered


def test_focus_target_shows_a_text_name_as_a_guess(tmp_path):
    from agent.loop import Loop
    from agent.memory import Memory
    from tests.agent.fakes import GridEnv, StubModel
    mem = Memory(tmp_path / "memory")
    mem.upsert("places", {"id": "hall", "name": "Hall", "screen": "world", "state": "place"})
    mem.upsert("entities", {"id": "person", "name": "NPC", "kind": "npc", "place": "hall"})
    loop = Loop(GridEnv(), StubModel([]), mem, "grid")
    key = loop.notebook.heard(1, None, "Hall", "The sign says PROF.")
    loop.notebook.apply_ops([{**add("q", target="thing:person"), "why": [key]}], 2)
    mem.call("person", "PROF", 3, tier="text")

    rendered = loop.notebook.render_focus(loop.world.label)

    assert "(target: NPC, maybe PROF; close this quest with done when it is achieved)" in rendered


def test_render_focus_shows_newest_cited_text_whole_and_cuts_older(tmp_path):
    nb = notebook(tmp_path)
    nb.heard(1, "Mira", "Hall", "old " + "x" * 220)
    nb.heard(2, "Mira", "Hall", "new " + "y" * 280)
    nb.apply_ops([{**add("q"), "why": ["t1", "t2"]}], 3)

    because = nb.render_focus(lambda ref: ref).split("Because:\n", 1)[1].split("\nRecent:", 1)[0].splitlines()

    assert len(because) == 2 and len(because[0]) == 160
    assert because[0].startswith('Mira, step 1: "old xxx')
    assert because[1] == 'Mira, step 2: "new ' + "y" * 280 + '"'


def test_crossed_exit_evidence_says_went_through(tmp_path):
    nb = notebook(tmp_path, label=lambda ref: "doorway" if ref == "thing:exit" else "Mira",
                  is_exit=lambda ref: ref == "thing:exit")

    assert nb._evidence({"target": "thing:exit", "by": "observe", "reason": "crossed"}) == "went through doorway"
    assert nb._evidence({"target": "thing:person", "by": "observe", "reason": "talked"}) == "talked to Mira, who said nothing yet"


def test_entered_thing_evidence_names_linked_place(tmp_path):
    links = {"thing:building": ["place:inside"]}.get
    nb = notebook(tmp_path, label=lambda ref: {"thing:building": "large house", "place:inside": "room with counters"}.get(ref, ref),
                  leads_to=links)
    nb.data["moves"] = [(4, "place:outside", "place:inside")]

    assert nb._evidence({"target": "thing:building", "by": "observe", "reason": "entered", "opened": 4, "closed": 4}) == "entered large house (room with counters)"


def test_exit_focus_wording_precedes_linked_place_wording(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value, is_exit=lambda ref: ref == "thing:door",
                  leads_to=lambda ref: ["place:inside"])
    nb.heard(1, None, "Outside", "Go through the door.")
    nb.apply_ops([add("q", target="thing:door")], 2)

    assert "Goal: Quest q (done when: you go through thing:door)" in nb.render_focus(lambda ref: ref)


def test_render_focus_limits_recent_to_four_lines_of_120_chars(tmp_path):
    nb = notebook(tmp_path)
    for step in range(6): nb.note(step, f"note {step} " + "x" * 200)

    recent = nb.render_focus(lambda ref: ref).split("Recent:\n", 1)[1].splitlines()

    assert len(recent) == 4
    assert all(len(line) <= 120 for line in recent)
    assert recent[0].startswith("- step 2: note 2") and recent[-1].startswith("- step 5: note 5")
    assert "note 0" not in "\n".join(recent) and "note 1" not in "\n".join(recent)


def test_render_focus_uses_supplied_recent_trace_rows(tmp_path):
    nb = notebook(tmp_path); nb.note(1, "Notebook log")

    recent = nb.render_focus(lambda ref: ref, recent=["step 4: approach door -> blocked"])

    assert "- step 4: approach door -> blocked" in recent
    assert "Notebook log" not in recent


def test_render_focus_empty_notebook_has_no_goal(tmp_path):
    nb = notebook(tmp_path)

    assert nb.render_focus(lambda ref: ref).startswith("Goal: (none)\nBecause:\nRecent:")


def test_v2_file_loads_as_empty(tmp_path):
    (tmp_path / "notebook.json").write_text(json.dumps({"facts": {}, "quests": [], "notes": []}), encoding="utf-8")

    nb = notebook(tmp_path)

    assert nb.data == {"text": [], "quests": [], "objectives": [], "last": {}, "here": None, "moves": [], "status": {}, "region": None}
    assert nb.log == []


def test_unknown_why_becomes_own_idea_and_closest_target_candidates(tmp_path):
    labels = {"place:hall": "Hall", "thing:mom": "MOM", "thing:guide": "Guide"}
    refs_by_label = {label: ref for ref, label in labels.items()}
    nb = notebook(tmp_path, ref=refs_by_label.get, label=lambda ref: labels.get(ref, ref), refs=lambda: list(labels))
    assert nb.apply_ops([add("q")], 1)[0]["result"] == "ok"
    for i in range(4): nb.heard(i, None, "Hall", f"Line {i}.")

    assert nb.apply_ops([{**add("q2"), "why": ["missing"]}], 5)[0]["result"] == "ok"
    assert nb.apply_ops([add("q3", target="Hal")], 6)[0]["result"] == "ok"

def test_uncited_add_is_own_idea_but_names_still_need_citations(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    nb.heard(3, None, "here", "A sign.")
    op = {**add("own"), "why": "Find somewhere new", "target": "unexplored"}
    assert nb.apply_ops([op], 4)[0]["result"] == "ok"
    quest = nb.data["quests"][0]
    assert quest["why"] == [] and quest["basis"] == "Find somewhere new" and quest["source"] == "own"
    assert quest["target"] == "unexplored"
    assert nb.apply_ops([{**add("cited"), "why": ["t1"]}], 5)[0]["result"] == "ok"
    assert nb.data["quests"][1]["why"] == ["t1"] and "source" not in nb.data["quests"][1]
    assert "(your own idea: Find somewhere new)" in nb.render()
    focus = nb.render_focus(lambda ref: ref)
    assert "done when: you reach a place you have not been before" in focus and "(your own idea: Find somewhere new)" in focus
    nb.heard(6, None, "here", "A sign.")
    assert nb.apply_ops([{"op": "name", "key": "thing:sign", "text": "Sign", "why": "A prose guess"}], 7)[0]["result"] == "error: why must cite game-text keys"

def test_unexplored_closes_only_on_place_first_seen_after_open(tmp_path):
    first = {"place:known": 3, "place:fresh": 12}
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None, place_first=first.get)
    assert nb.apply_ops([{**add("new"), "why": "Explore", "target": "unexplored"}], 10)[0]["result"] == "ok"
    assert nb.observe(11, "place:known") == []
    assert nb.observe(12, "place:fresh") == ["new"]
    assert nb._evidence(nb.data["quests"][0]) == "reached a place you have not been before"

def test_unexplored_uses_retargeted_step(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None, place_first=lambda place: 8)
    assert nb.apply_ops([{**add("new"), "why": "Explore"}], 2)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "target", "key": "new", "target": "unexplored"}], 7)[0]["result"] == "ok"
    assert nb.observe(8, "place:just_seen") == ["new"]


def test_unexplored_reaches_first_region_entry_and_persists_region(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    assert nb.data["region"] is None
    assert nb.apply_ops([{**add("new"), "target": "unexplored"}], 10)[0]["result"] == "ok"
    region = {"id": "region-2", "place": "place:town", "first": 11, "visits": 1}
    assert nb.observe(11, "place:town", region=region) == ["new"]
    assert nb.data["region"] == "region-2"
    assert notebook(tmp_path).data["region"] == "region-2"


def test_add_with_unknown_target_keeps_the_quest_without_a_target(tmp_path):
    ties = {"exit: stairs": [("thing:stairs_a", "Hall"), ("thing:stairs_b", "Room")]}
    nb = notebook(tmp_path, ties=lambda text: ties.get(text, []))
    for text in ("What is his name again?", "Introduction", "Begin your adventure", "PROF. OAK, next door, is looking for you."):
        nb.heard(0, None, "room", text)
    op = {"op": "add", "key": "q3", "text": "Find Professor Oak (t4: 'PROF. OAK, next door, is looking for you.')", "why": ["t4"], "target": "PROF. OAK"}

    assert nb.apply_ops([op], 57)[0]["result"] == "ok"
    quest = nb.data["quests"][-1]
    assert quest["target"] is None and quest["text"] == op["text"] and quest["why"] == ["t4"]
    assert nb.focus == "q3"
    assert nb.apply_ops([add("ambiguous", target="exit: stairs")], 58)[0]["result"].startswith('error: target "exit: stairs" is ambiguous:')


def test_closed_thing_quest_shows_current_label_and_who_said(tmp_path):
    nb = notebook(tmp_path, ref={"person": "thing:a"}.get, label=lambda ref: {"thing:a": "MOM"}.get(ref, ref))
    nb.heard(1, "MOM", "kitchen", "Go find the professor.", who="thing:a")
    assert nb.apply_ops([add("q", target="person")], 2)[0]["result"] == "ok"
    nb.heard(39, "MOM", "kitchen", "Ah, you came back.", who="thing:a")
    assert nb.apply_ops([{"op": "done", "key": "q", "reason": "talked to MOM, who said t1"}], 39)[0]["result"] == "ok"
    nb.heard(44, "MOM", "room", "PROF next door is looking for you.", who="thing:a")

    rendered = nb.render()

    assert '- q "Quest q": done at step 39 — talked to MOM, who said t' in rendered
    assert "PROF next door" in rendered
    assert "talked to person" not in rendered


def test_ambiguous_target_lists_each_candidate_ref(tmp_path):
    ties = {"exit: stairs": [("thing:e_exit_stairs", "tiled room"), ("thing:e_exit_stairs_2", "room")]}
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None,
                  ties=lambda text: ties.get(text, []), label=lambda ref: ref, refs=lambda: ["thing:e_exit_right_passage"])
    nb.heard(1, None, "Hall", "Go on.")

    assert nb.apply_ops([add("q", target="exit: stairs")], 2)[0]["result"] == \
        'error: target "exit: stairs" is ambiguous: thing:e_exit_stairs (tiled room), thing:e_exit_stairs_2 (room); use one of these refs'
    assert nb.data["quests"] == []


def test_exit_quest_closes_on_a_crossing_from_its_opening_even_if_target_is_set_later(tmp_path):
    route = {"thing:stairs": ("place:tiled", "place:room")}.get
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None, route=route)
    nb.heard(1, None, "Hall", "Go on.")
    nb.observe(1, "place:tiled")
    assert nb.apply_ops([add("q")], 2)[0]["result"] == "ok"
    assert nb.observe(3, "place:room") == []  # crossed before any target existed

    assert nb.apply_ops([{"op": "target", "key": "q", "target": "thing:stairs"}], 4)[0]["result"] == "ok"

    quest = nb.data["quests"][0]
    assert quest["status"] == "open" and quest["target"] is None
    assert quest["reached"] == {"step": 4, "reason": "crossed", "target": "thing:stairs"}


def test_exit_quest_closes_on_crossing_after_target_was_set_but_not_in_reverse(tmp_path):
    route = {"thing:stairs": ("place:tiled", "place:room")}.get
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None, route=route)
    nb.heard(1, None, "Hall", "Go on.")
    nb.observe(1, "place:tiled")
    nb.observe(2, "place:room")  # the stairs' crossing, two steps before the quest opens
    assert nb.apply_ops([add("late")], 5)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "target", "key": "late", "target": "thing:stairs"}], 6)[0]["result"] == "ok"
    assert nb.data["quests"][0]["status"] == "open"  # crossed before it opened: not the step before its opening

    assert nb.observe(7, "place:tiled") == []  # back up the other way: not this exit's route
    assert nb.observe(8, "place:room") == ["late"]  # crossed after the target was set
    assert nb.data["quests"][0]["status"] == "open" and nb.data["quests"][0]["target"] is None
    assert nb.data["quests"][0]["reached"] == {"step": 8, "reason": "crossed", "target": "thing:stairs"}


def test_thing_quest_closes_entered_when_target_is_set_after_linked_move(tmp_path):
    links = {"thing:building": ["place:inside"]}.get
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None,
                  leads_to=links)
    nb.heard(1, None, "Outside", "Go inside.")
    nb.observe(0, "place:outside")
    nb.observe(1, "place:inside")  # opened - 1
    assert nb.apply_ops([add("q")], 2)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "target", "key": "q", "target": "thing:building"}], 3)[0]["result"] == "ok"

    quest = nb.data["quests"][0]
    assert quest["status"] == "open" and quest["target"] is None and quest["reached"]["reason"] == "entered"


def test_thing_quest_closes_entered_on_later_linked_move_but_ignores_other_place(tmp_path):
    links = {"thing:building": ["place:inside"]}.get
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None,
                  leads_to=links)
    nb.heard(1, None, "Outside", "Go inside.")
    nb.observe(1, "place:outside")
    assert nb.apply_ops([add("q", target="thing:building")], 2)[0]["result"] == "ok"

    assert nb.observe(3, "place:elsewhere") == []
    assert nb.data["quests"][0]["status"] == "open"
    assert nb.observe(4, "place:inside") == ["q"]
    quest = nb.data["quests"][0]
    assert quest["status"] == "open" and quest["target"] is None and quest["reached"]["reason"] == "entered"


def test_name_op_names_a_thing_from_cited_text(tmp_path):
    named = []
    nb = notebook(tmp_path, ref=lambda t: "thing:e1" if t == "e1" else None, name=lambda ref, text, key, step: named.append((ref.partition(":")[2], text, key, step)))
    key = nb.heard(3, "Sign", "here", "A BALL OF FIRE")
    rows = nb.apply_ops([{"op": "name", "key": "e1", "text": "Fire ball", "why": [key]}, {"op": "name", "key": "e1", "text": "Nope"},
                         {"op": "name", "key": "zzz", "text": "X", "why": [key]}, {"op": "name", "key": "e1", "text": "", "why": [key]}], 4)
    assert [r["result"] for r in rows][0] == "ok" and all(r["result"].startswith("error") for r in rows[1:])
    assert named == [("e1", "Fire ball", key, 4)]


def test_name_op_names_a_place_and_resolves_its_guess(tmp_path):
    from agent.loop import Loop
    from agent.memory import Memory
    from tests.agent.fakes import GridEnv, StubModel
    mem = Memory(tmp_path / "memory")
    mem.upsert("places", {"id": "hall", "name": "Hall", "screen": "world", "state": "place"})
    loop = Loop(GridEnv(), StubModel([]), mem, "grid")
    key = loop.notebook.heard(1, None, "Hall", "A sign says LAB.")

    result = loop.notebook.apply_ops([{"op": "name", "key": "place:hall", "text": "LAB", "why": [key]}], 2)

    assert result[0]["result"] == "ok"
    assert loop.world.ref("LAB") == "place:hall"
    assert loop.world.label("place:hall") == "LAB"
    assert loop.notebook.apply_ops([{"op": "name", "key": "unknown", "text": "X", "why": [key]}], 3)[0]["result"] == 'error: "unknown" names no known thing or place; closest: LAB'


def test_name_error_lists_closest_label(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: "place:lab" if value == "Oak's Lab" else None,
                  refs=lambda: ["place:lab"], label=lambda _: "Oak's Lab")
    key = nb.heard(1, None, "Room", "The laboratory is nearby.")

    result = nb.apply_ops([{"op": "name", "key": "oak", "text": "Oak", "why": [key]}], 2)

    assert result[0]["result"] == 'error: "oak" names no known thing or place; closest: Oak\'s Lab'


def test_name_of_another_place_reports_its_label(tmp_path):
    from agent.loop import Loop
    from agent.memory import Memory
    from tests.agent.fakes import GridEnv, StubModel
    mem = Memory(tmp_path / "memory")
    for ident, name in (("hall", "Hall"), ("lab", "Laboratory")):
        mem.upsert("places", {"id": ident, "name": name, "screen": "world", "state": "place"})
    loop = Loop(GridEnv(), StubModel([]), mem, "grid")
    key = loop.notebook.heard(1, None, "Hall", "A sign says LAB.")
    loop.notebook.observe(1, "place:hall")

    result = loop.notebook.apply_ops([{"op": "name", "key": "place:lab", "text": "LAB", "why": [key]}], 2)

    assert result[0]["result"] == "ok (named LAB, not where you are)"


def test_place_target_refused_where_you_are(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith("place:") else None)
    nb.heard(1, None, "here", "A map.")
    nb.observe(1, "place:here")
    here = 'you are already in here; a place target closes when you arrive there, so give a target only if going there is the outcome'

    assert nb.apply_ops([add("q", target="place:here")], 2)[0]["result"] == f"error: {here}"
    assert nb.data["quests"] == []
    assert nb.apply_ops([add("q", target="place:there")], 3)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "target", "key": "q", "target": "place:here"}], 4)[0]["result"] == f"error: {here}"
    assert nb.data["quests"][0]["target"] == "place:there"
    assert nb.apply_ops([{"op": "target", "key": "q", "target": "place:elsewhere"}], 5)[0]["result"] == "ok"

def test_frontier_targets_resolve_by_id_and_label_and_close_with_map_result(tmp_path):
    frontiers = {"f1": {"id": "f1", "kind": "frontier", "src": "map", "name": "north edge A (2 unseen)", "status": "open", "continues": ["f2"]},
                 "f2": {"id": "f2", "kind": "frontier", "src": "map", "name": "north edge B (3 unseen)", "status": "open"}}
    refs = {"north edge A (2 unseen)": "thing:f1", "f1": "thing:f1"}
    nb = notebook(tmp_path, ref=lambda target: refs.get(str(target), target if str(target).startswith("thing:") else None),
                  canon=lambda target: target, label=lambda target: frontiers[str(target).partition(":")[2]]["name"],
                  frontier_state=lambda target: frontiers.get(str(target).partition(":")[2]))
    assert nb._resolve("f1") == "thing:f1"
    assert nb._resolve("north edge A (2 unseen)") == "thing:f1"
    nb.apply_ops([add("q", target="north edge A (2 unseen)")], 1, "")
    nb.observe(2, "place:room")
    frontiers["f1"].update(status="resolved", resolved_step=3)
    closed = nb.observe(3, "place:room")
    assert closed == ["q"] and nb.data["quests"][0]["status"] == "open" and nb.data["quests"][0]["target"] is None
    assert nb.data["quests"][0]["reached"]["reason"] == "explored"
    assert "map continues at north edge B" in nb._evidence(nb.data["quests"][0])

def test_notebook_resolves_frontier_with_world_id_and_exact_short_or_full_label(tmp_path):
    from agent.memory import Memory
    from agent.world import World
    mem = Memory(tmp_path / "memory")
    mem.upsert("places", {"id": "room", "name": "Room", "screen": "world", "state": "place", "first": 1, "last": 1, "edges": [], "visits": 1})
    mem.upsert("entities", {"id": "frontier-1", "kind": "frontier", "src": "map", "place": "room", "tile": [0, -2], "cells": [[0, -2]], "size": 1, "side": "north edge", "letter": "B", "name": "north edge B (1 unseen)", "status": "open"})
    world = World(mem, 16); world.current_place, world.pos = "room", (0, 0)
    nb = Notebook(tmp_path / "notes", ref=world.ref, canon=world.canon, label=world.label,
                  frontier_state=lambda ref: mem.get("entities", str(ref).partition(":")[2]))
    expected = "thing:frontier-1"
    assert [nb._resolve(value) for value in ("frontier-1", "thing:frontier-1", "North EDGE b", "north edge B (1 unseen)")] == [expected] * 4

def test_frontier_quest_closes_when_entering_new_place_through_it(tmp_path):
    frontiers = {"f1": {"id": "f1", "kind": "frontier", "src": "map", "name": "north edge A (2 unseen)", "status": "open"}}
    nb = notebook(tmp_path, ref=lambda target: "thing:f1" if target == "north edge A (2 unseen)" else None,
                  canon=lambda target: target, label=lambda target: "north edge A",
                  frontier_state=lambda target: frontiers.get(str(target).partition(":")[2]),
                  frontier_entered=lambda *args: True)
    nb.observe(1, "place:room")
    nb.apply_ops([add("q", target="north edge A (2 unseen)")], 2, "")
    assert nb.observe(3, "place:new") == ["q"]
    assert nb.data["quests"][0]["reached"]["reason"] == "entered"
    assert "entered north edge A" in nb._evidence(nb.data["quests"][0])


def test_expected_quests_record_right_wrong_and_open_verdicts_and_render_guesses(tmp_path):
    frontiers = {}
    nb = notebook(tmp_path, ref=lambda value: value if str(value).startswith(("place:", "thing:")) else None,
                  canon=lambda value: value, label=lambda value: "north Fuchsia" if str(value).endswith(":f") else str(value).partition(":")[2],
                  frontier_state=lambda value: frontiers.get(str(value).partition(":")[2]),
                  place_first=lambda place: 1, ground_far=lambda place, since: True)
    t1 = nb.heard(1, None, "p", "Old notes")
    nb.apply_ops([{"op": "add", "key": "right", "text": "Find a city", "why": [t1], "expect": "the Viridian City"}], 2)
    nb.heard(3, None, "p", "Viridian is nearby")
    nb.apply_ops([{"op": "done", "key": "right", "reason": "found"}], 4)
    assert nb.data["quests"][0]["verdict"] == "right"
    t2 = nb.heard(5, None, "p", "Old notes")
    nb.apply_ops([{"op": "add", "key": "stopwords", "text": "Find route", "why": [t2], "expect": "the city route"}], 6)
    nb.heard(7, None, "p", "The city route is known")
    nb.apply_ops([{"op": "done", "key": "stopwords", "reason": "found"}], 8)
    assert next(q for q in nb.data["quests"] if q["key"] == "stopwords")["verdict"] == "right"

    frontiers["f"] = {"kind": "frontier", "src": "map", "status": "open"}
    t3 = nb.heard(9, None, "p", "Old notes")
    nb.apply_ops([{"op": "add", "key": "wrong", "text": "Search north", "why": [t3], "target": "thing:f", "expect": "Fuchsia Town"}], 10)
    nb.observe(11, "p")
    frontiers["f"].update(status="resolved", resolved_step=12)
    nb.observe(12, "p")
    wrong = next(q for q in nb.data["quests"] if q["key"] == "wrong")
    assert wrong["status"] == "open" and wrong["target"] is None and "target reached" in nb.render()
    assert "guessed Fuchsia Town" not in nb.render()

    t4 = nb.heard(13, None, "p", "Old notes")
    nb.apply_ops([{"op": "add", "key": "open", "text": "Find another town", "why": [t4], "target": "unexplored", "expect": "Lavender Town"}], 14)
    nb.observe(15, "p")
    open_quest = next(q for q in nb.data["quests"] if q["key"] == "open")
    assert open_quest["status"] == "open" and open_quest["reached"]["reason"] == "new ground"


def test_named_place_since_opening_can_confirm_expected_quest(tmp_path):
    ref = lambda value: value if str(value).startswith(("place:", "thing:")) else None
    canon = lambda value: value
    nb = notebook(tmp_path, ref=ref, canon=canon, name=lambda *args: {"kind": None})
    t1 = nb.heard(1, None, "p", "Old note")
    nb.apply_ops([{"op": "add", "key": "q", "text": "Go there", "why": [t1], "expect": "Viridian City"}], 2)
    t2 = nb.heard(3, None, "p", "The town has a sign")
    nb.apply_ops([{"op": "name", "key": "place:p", "text": "Viridian City", "why": [t2]}], 4)
    reloaded = notebook(tmp_path, ref=ref, canon=canon)
    assert reloaded.data["names"] == nb.data["names"]
    reloaded.apply_ops([{"op": "done", "key": "q", "reason": "there"}], 5)
    assert reloaded.data["quests"][0]["verdict"] == "right"


def test_expected_name_words_must_come_from_one_named_place_or_spot(tmp_path):
    ref = lambda value: value if str(value).startswith(("place:", "thing:")) else None
    nb = notebook(tmp_path, ref=ref, canon=lambda value: value, name=lambda *args: {"kind": None})
    t1 = nb.heard(1, None, "p", "Old note")
    nb.apply_ops([{"op": "add", "key": "q", "text": "Find it", "why": [t1], "expect": "Viridian Forest"}], 2)
    t2 = nb.heard(3, None, "p", "A sign")
    nb.apply_ops([{"op": "name", "key": "place:a", "text": "Viridian", "why": [t2]}], 4)
    t3 = nb.heard(5, None, "p", "Another sign")
    nb.apply_ops([{"op": "name", "key": "place:b", "text": "Forest", "why": [t3]}], 6)
    nb.apply_ops([{"op": "done", "key": "q", "reason": "found"}], 7)
    assert nb.data["quests"][0]["verdict"] == "open"


def test_wrong_guess_evidence_survives_reopen_and_retarget(tmp_path):
    nb = notebook(tmp_path)
    nb.apply_ops([{"op": "add", "key": "first", "text": "Find Viridian City", "why": "Find it", "expect": "Viridian City", "target": "unexplored"}], 1)
    nb.apply_ops([{"op": "drop", "key": "first", "reason": "not found"}], 2)
    nb.apply_ops([{"op": "add", "key": "second", "text": "Find Lavender Town", "why": "Find it", "expect": "Lavender Town", "target": "unexplored"}], 3)
    nb.apply_ops([{"op": "drop", "key": "second", "reason": "not found"}], 4)
    nb = notebook(tmp_path)
    nb.apply_ops([{"op": "reopen", "key": "first", "reason": "try again"}], 5)
    nb.apply_ops([{"op": "target", "key": "first", "target": "unexplored", "expect": "Pewter City"}], 6)
    rendered = nb.render()
    assert "guessed Viridian City unexplored: wrong, step 2" in rendered
    assert "guessed Lavender Town unexplored: wrong, step 4" in rendered
    assert "guessed Pewter City" not in rendered


def test_closed_quests_fold_only_when_text_status_and_target_match(tmp_path):
    nb = notebook(tmp_path)
    quests = [
        {"key": "q12", "text": "Find the gate!", "status": "done", "closed": 12, "reason": "Found it", "target": "place:a"},
        {"key": "q13", "text": "find the gate", "status": "done", "closed": 13, "reason": "Found it again", "target": "place:a"},
        {"key": "q14", "text": "find the gate", "status": "dropped", "closed": 14, "reason": "Changed plans", "target": "place:a"},
        {"key": "q15", "text": "find the gate", "status": "done", "closed": 15, "reason": "Different target", "target": "place:b"},
    ]
    nb.data["quests"] = quests
    rendered = nb.render()
    assert '- q12–q13 "find the gate": done 2× (last at step 13 — Found it again)' in rendered
    assert '- q14 "find the gate": dropped at step 14 — Changed plans' in rendered
    assert '- q15 "find the gate": done at step 15 — Different target' in rendered


def test_open_quest_notes_matching_closed_history(tmp_path):
    nb = notebook(tmp_path)
    nb.data["quests"] = [
        {"key": "q1", "text": "Find Mira!", "status": "done", "closed": 1, "reason": "Mira left"},
        {"key": "q2", "text": "find mira", "status": "dropped", "closed": 2, "reason": "Look elsewhere"},
        {"key": "q3", "text": "Find Mira", "status": "open", "closed": None},
    ]
    assert "(closed before: done 1×, dropped 1×; last: Look elsewhere)" in nb.render()


def test_quest_add_keeps_lesson_citations_from_why(tmp_path):
    nb = notebook(tmp_path)
    assert nb.apply_ops([{"op": "add", "key": "q", "text": "Use the map", "why": "l7 and l12 helped"}], 1)[0]["result"] == "ok"
    assert nb.data["quests"][0]["lessons"] == ["l7", "l12"]
    assert "(uses l7, l12)" in nb.render()


def test_inert_render_is_byte_identical_with_eight_texts_and_unique_closed_quests(tmp_path):
    nb = notebook(tmp_path)
    for i in range(8): nb.heard(i, "Guide", "Hall", f"Line {i}")
    nb.data["quests"] = [{"key": f"q{i}", "text": f"Quest {i}", "status": "done", "closed": i, "reason": f"Reason {i}"} for i in range(5)]
    expected = "Your last ops (step 0):\nYour last why:\n\nObjectives (from game text):\nOpen quests (first is worked on now):\nRecently closed:\n" + "\n".join(f'- q{i} "Quest {i}": done at step {i} — Reason {i}' for i in (4, 3, 2, 1, 0)) + "\nGame text:\n" + "\n".join(f't{i+1} Guide at Hall: "Line {i}"' for i in range(8))
    assert nb.render() == expected


def test_render_stays_under_4500_for_two_hundred_texts_and_sixty_quests(tmp_path):
    nb = notebook(tmp_path)
    for i in range(200): nb.heard(i, None, "Hall", f"Message {i} " + "x" * 1200)
    nb.data["quests"] = [
        {"key": f"open{i}", "text": f"Open objective {i}: " + "o" * 170, "status": "open", "why": []}
        for i in range(5)
    ] + [
        {"key": f"q{i}", "text": f"Closed objective {i // 11}: " + "c" * 55, "status": "done", "closed": i, "reason": "Reached"}
        for i in range(55)
    ]
    rendered = nb.render()
    assert len(rendered) <= 4500
    assert "Earlier:" in rendered and "Game text:" in rendered


def test_earlier_keeps_latest_literal_text_for_normalized_duplicates_in_newest_first_order(tmp_path):
    nb = notebook(tmp_path)
    nb.heard(0, None, "Hall", "Meet Mira at Blue Door.")
    nb.heard(1, None, "Hall", "meet MiRa at blue door!")
    nb.heard(2, None, "Hall", "Carry the red key.")
    for i in range(8): nb.heard(i + 3, None, "Hall", f"Recent {i}")

    lines = nb.render().splitlines()
    earlier = lines.index("Earlier:")
    assert lines[earlier + 1] == 't3 text at Hall: "Carry the red key."'
    assert lines[earlier + 2] == 't2 text at Hall: "meet MiRa at blue door!"'
    assert not any(line.startswith("t1 text") for line in lines)


def test_earlier_block_includes_separators_within_nine_hundred_characters(tmp_path):
    nb = notebook(tmp_path)
    for i in range(30): nb.heard(i, None, "Hall", f"Unique {i} " + "x" * 200)

    lines = nb.render().splitlines()
    start = lines.index("Earlier:")
    end = lines.index("Game text:", start + 1)
    assert len("\n".join(lines[start:end])) <= 900
    assert any(line.startswith("t23 text") for line in lines[end + 1:])


def test_earlier_shrinks_to_fit_crowded_render_without_cutting_citations_or_recent_text(tmp_path):
    nb = notebook(tmp_path)
    nb.heard(0, None, "Hall", "A cited old fact")
    for i in range(1, 200): nb.heard(i, None, "Hall", f"Message {i} " + "x" * 1200)
    nb.data["quests"] = [
        {"key": f"open{i}", "text": f"Open objective {i}: " + "o" * 380, "status": "open", "why": ["t1"] if i == 0 else []}
        for i in range(5)
    ] + [
        {"key": f"q{i}", "text": f"Closed objective {i // 11}: " + "c" * 65, "status": "done", "closed": i, "reason": "Reached"}
        for i in range(55)
    ]

    rendered = nb.render()
    lines = rendered.splitlines()
    start, end = lines.index("Earlier:"), lines.index("Game text:")
    earlier_block = "\n".join(lines[start:end])
    assert len(rendered) <= 4500 and len(earlier_block) < 900
    assert 't1 text at Hall: "A cited old fact"' in rendered
    assert any(line.startswith('t200 text at Hall: "Message 199') for line in lines[end + 1:])


def test_objective_requires_game_text_and_renders_before_quests(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    nb.heard(1, "Guide", "Town", "Visit the workshop.")
    assert nb.apply_ops([{"op": "objective", "key": "x1", "text": "Visit the workshop", "why": ["t1"]}], 2)[0]["result"] == "error: objective key must be oN"
    assert nb.apply_ops([{"op": "objective", "key": "o1", "text": "Visit the workshop", "why": []}], 2)[0]["result"] == "error: objective why must cite game-text keys"
    assert nb.apply_ops([{"op": "objective", "key": "o1", "text": "Visit the workshop", "why": ["t1"]}], 3)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "add", "key": "q1", "text": "Find the entrance", "for": "o9"}], 4)[0]["result"] == "error: for must name an open objective (open: o1)"
    assert nb.apply_ops([{"op": "add", "key": "q1", "text": "Find the entrance", "for": "o1"}], 5)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "target", "key": "q1", "target": "place:elsewhere", "for": "o1"}], 6)[0]["result"] == "ok"
    rendered = nb.render()
    assert rendered.index("Objectives (from game text):") < rendered.index("Open quests")
    assert '- o1: Visit the workshop (t1: "Visit the workshop.")' in rendered
    assert "[for o1]" in rendered
    focus = nb.render_focus(lambda target: target)
    assert focus.index("Objective: Visit the workshop") < focus.index("Goal: reach place:elsewhere (retargeted step 6; earlier wording: Find the entrance)")


def test_done_closes_open_objective_and_lists_it_in_recently_closed(tmp_path):
    nb = notebook(tmp_path)
    nb.heard(1, None, "Town", "Find the workshop.")
    assert nb.apply_ops([{"op": "objective", "key": "o1", "text": "Find the workshop", "why": ["t1"]}], 2)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "done", "key": "o1", "reason": "The workshop is open."}], 3)[0]["result"] == "ok"
    assert nb.data["objectives"][0]["status"] == "done"
    assert "Recently closed:" in nb.render() and '- o1 "Find the workshop": done at step 3' in nb.render()


def test_reached_quest_stays_open_until_done_or_two_unanswered_plans(tmp_path):
    frontiers = {"f": {"kind": "frontier", "src": "map", "status": "open"}}
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None,
                  frontier_state=lambda target: frontiers.get(str(target).partition(":")[2]))
    nb.heard(1, None, "Town", "Explore north.")
    assert nb.apply_ops([add("q", target="thing:f")], 2)[0]["result"] == "ok"
    frontiers["f"].update(status="resolved", resolved_step=3)
    assert nb.observe(3, "place:town") == ["q"]
    quest = nb.data["quests"][0]
    assert quest["status"] == "open" and quest["target"] is None
    assert quest["reached"] == {"step": 3, "reason": "explored", "target": "thing:f"}
    assert "target reached: explored; keep working toward the goal until the strategist decides" in nb.render_focus(lambda target: target)
    seen = {"q"}
    assert nb.unanswered_reached(4, [{"op": "done", "key": "other", "result": "ok"}], seen) == []
    assert quest["status"] == "open" and quest["reached"]["unanswered"] == 1
    saved = json.loads(nb.file.read_text(encoding="utf-8"))["quests"][0]["reached"]
    assert saved["unanswered"] == 1
    assert nb.unanswered_reached(5, [], seen) == ["q"]
    assert quest["status"] == "done" and quest["reason"] == "(not answered) explored" and quest["by"] == "fallback" and quest["target"] == "thing:f" and "reached" not in quest


def test_planner_done_closes_reached_quest_and_target_op_clears_reached(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None)
    nb.heard(1, None, "Town", "Explore north.")
    assert nb.apply_ops([add("q", target="unexplored")], 2)[0]["result"] == "ok"
    quest = nb.data["quests"][0]
    quest["reached"] = {"step": 3, "reason": "reached", "target": "unexplored"}
    quest["target"] = None
    assert nb.apply_ops([{"op": "done", "key": "q", "reason": "Found the new place"}], 4)[0]["result"] == "ok"
    assert quest["status"] == "done" and quest["closed"] == 4 and quest["target"] == "unexplored" and "reached" not in quest
    assert nb.apply_ops([{"op": "reopen", "key": "q", "reason": "Need another route"}], 5)[0]["result"] == "ok"
    quest["reached"] = {"step": 6, "reason": "explored", "target": "thing:f"}
    assert nb.apply_ops([{"op": "target", "key": "q", "target": "place:next"}], 7)[0]["result"] == "ok"
    assert quest["target"] == "place:next" and "reached" not in quest


def test_focused_quest_targeting_actor_who_left_is_reached_with_last_seen_step(tmp_path):
    actor = {"kind": "npc", "status": "gone", "note": "left: step 9", "last": 7}
    nb = notebook(tmp_path, ref=lambda target: target, frontier_state=lambda target: actor)
    nb.apply_ops([add("q", target="thing:guide")], 2)

    assert nb.observe(10, None) == ["q"]
    quest = nb.data["quests"][0]
    assert quest["reached"] == {"step": 10, "reason": "it is not here any more (last seen step 7)", "target": "thing:guide"}
    assert quest["target"] is None


def test_retarget_text_replaces_quest_wording_and_later_retarget_shows_it_as_earlier(tmp_path):
    nb = notebook(tmp_path, ref=lambda value: value if value.startswith(("place:", "thing:")) else None,
                  label=lambda target: "Harbor")
    nb.heard(1, None, "Town", "Find the harbor.")
    assert nb.apply_ops([{"op": "add", "key": "q", "text": "Find the old harbor", "why": ["t1"]}], 2)[0]["result"] == "ok"
    quest = nb.data["quests"][0]

    result = nb.apply_ops([{"op": "target", "key": "q", "target": "place:harbor", "text": "Visit the harbor"}], 3)
    assert result[0]["result"] == "ok"
    assert quest["text"] == "Visit the harbor" and quest["texts"] == ["Find the old harbor"]
    assert "Goal: Visit the harbor" in nb.render_focus(lambda target: "Harbor")

    assert nb.apply_ops([{"op": "target", "key": "q", "target": "thing:harbor"}], 4)[0]["result"] == "ok"
    assert "Goal: reach Harbor (retargeted step 4; earlier wording: Visit the harbor)" in nb.render_focus(lambda target: "Harbor")
    quest["reached"] = {"step": 5, "reason": "arrived", "target": "thing:harbor"}
    quest["target"] = None
    assert "Goal: reach Harbor (retargeted step 4; earlier wording: Visit the harbor) (target reached: arrived; keep working toward the goal until the strategist decides)" in nb.render_focus(lambda target: "Harbor")


def test_quest_never_retargeted_keeps_its_current_goal_line(tmp_path):
    nb = notebook(tmp_path)
    assert nb.apply_ops([{"op": "add", "key": "q", "text": "Find the harbor", "why": "A goal"}], 1)[0]["result"] == "ok"
    assert "Goal: Find the harbor" in nb.render_focus(lambda target: target)


def test_quest_steps_add_rewrite_and_render_current_and_next_outcomes(tmp_path):
    nb = notebook(tmp_path, quest_steps=True)
    steps = [{"goal": "leave house", "done_when": "outside"},
             {"goal": "get starter", "done_when": "starter received"},
             {"goal": "enter lab", "done_when": "inside lab"}]
    assert nb.apply_ops([dict(add("q1"), steps=steps)], 1)[0]["result"] == "ok"
    quest = nb.data["quests"][0]
    assert quest["steps"] == [dict(row, status="open") for row in steps] and quest["cursor"] == 0
    assert nb.mark_step_done("q1", 2)
    replacement = [{"goal": "walk around fence", "done_when": "past fence"}]
    assert nb.apply_ops([{"op": "steps", "key": "q1", "steps": replacement}], 3)[0]["result"] == "ok"
    assert quest["steps"] == [dict(steps[0], status="done"), dict(replacement[0], status="open")]
    assert quest["cursor"] == 1

    quest.update(steps=[dict(row, status="open") for row in steps], cursor=0)
    focus = nb.render_focus(lambda target: target)
    assert "Now: step 1/3: leave house (done when: outside)" in focus
    assert "Then: get starter (done when: starter received)" in focus
    assert "Then: enter lab (done when: inside lab)" in focus
    rendered = nb.render()
    assert "current: leave house" in rendered and "next: get starter" in rendered


def test_steps_are_ignored_without_quest_steps_flag(tmp_path):
    nb = notebook(tmp_path)
    assert nb.apply_ops([dict(add("q1"), steps=[{"goal": "leave", "done_when": "outside"}])], 1)[0]["result"] == "ok"
    assert "steps" not in nb.data["quests"][0]
    assert nb.apply_ops([{"op": "steps", "key": "q1", "steps": [{"goal": "leave", "done_when": "outside"}]}], 2)[0]["result"] == "error: unknown op"


def test_invalid_quest_steps_are_rejected_and_closed_quests_cannot_rewrite_them(tmp_path):
    nb = notebook(tmp_path, quest_steps=True)
    for index, done_when in enumerate(("x" * 81, "", "   "), 1):
        invalid = [{"goal": "leave", "done_when": done_when}]
        assert nb.apply_ops([dict(add(f"bad{index}"), steps=invalid)], index)[0]["result"].startswith("error: steps must be")
    assert nb.data["quests"] == []
    valid = [{"goal": "leave", "done_when": "outside"}]
    assert nb.apply_ops([dict(add("q1"), steps=valid)], 4)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "done", "key": "q1", "reason": "complete"}], 5)[0]["result"] == "ok"
    assert nb.apply_ops([{"op": "steps", "key": "q1", "steps": valid}], 6)[0]["result"] == "error: q1 is closed (done at step 5); reopen it first"
