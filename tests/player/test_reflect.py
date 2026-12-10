from types import SimpleNamespace

from player import card, notes, reflect
from player.decide import Decision
from player.map import _Area
from tests.agent.fakes import StubModel
from tests.player.screens import sensed


def reply(data, ms=5.0): return SimpleNamespace(data=data, ms=ms)
def decision(**kw): return Decision(do=0, note="", keys=[], calls=1, ms=0.0, **kw)
def step(sid, text, done_when, status="todo", since=0, **extra): return {"id": sid, "text": text, "done_when": done_when, "status": status, "parent": None, "tries": 0, "since": since, **extra}
def write_plan(s, steps, failed=None): reflect.save_plan(s.map.folder, {"goal": "Find Oak", "steps": steps, "failed": failed or {}})
def plan_of(s): return reflect.load_plan(s.map.folder)
def rv(): return SimpleNamespace(leads=[])  # the reviewer's lead list: the only thing before() reads from it


def quiet(s):
    """A reflector whose place is already known, so only the trigger a test sets can make reflect due."""
    refl = reflect.Reflector(); refl.areas.add(s.map.area); return refl


def recorded(monkeypatch):
    """reflect replaced by a recorder: the trigger tests check why it was called, not what it wrote."""
    calls = []
    monkeypatch.setattr(reflect, "reflect", lambda model, s, why, game="": calls.append(why))
    return calls


def test_a_step_closes_when_its_quoted_words_appear_in_a_text_read_since_it_began(tmp_path, monkeypatch):
    calls = recorded(monkeypatch)
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [step("g1", "Get Oak's Pokemon", 'a text says "COME TO MY LAB"', "doing")])
    s.texts = ["Welcome to the world!", "PROF. OAK: COME TO MY LAB!"]
    quiet(s).before(None, s, rv())
    assert plan_of(s)["steps"][0]["status"] == "done" and calls == ["step g1 done"]


def test_a_text_read_before_the_step_began_does_not_close_it(tmp_path, monkeypatch):
    calls = recorded(monkeypatch)
    s = sensed(tmp_path); s.step = 5
    s.texts = ["PROF. OAK: COME TO MY LAB!"]
    write_plan(s, [step("g1", "Get Oak's Pokemon", 'a text says "COME TO MY LAB"', "doing", since=1)])
    quiet(s).before(None, s, rv())
    assert plan_of(s)["steps"][0]["status"] == "doing" and calls == []


def test_a_step_whose_done_test_names_the_place_closes_when_the_player_is_there(tmp_path, monkeypatch):
    calls = recorded(monkeypatch)
    s = sensed(tmp_path); s.step = 5
    s.map.areas[s.map.area].names[tuple(s.map.pos)] = "PALLET TOWN"
    write_plan(s, [step("g1", "Reach Pallet Town", "arrive in Pallet Town", "doing")])
    quiet(s).before(None, s, rv())
    assert plan_of(s)["steps"][0]["status"] == "done" and calls == ["step g1 done"]


def test_an_unproven_check_is_ignored_and_reported_once_on_the_next_state(tmp_path):
    s = sensed(tmp_path); s.texts = ["Welcome to the world!"]
    write_plan(s, [step("g1", "Get Oak's Pokemon", 'a text says "COME TO MY LAB"', "doing")])
    quiet(s).after(s, decision(check={"done": [{"id": "g1", "quote": "nothing like that was said"}]}))
    assert plan_of(s)["steps"][0]["status"] == "doing"
    line = "Your check of g1 was ignored: quote the game's words or name the place you arrived in."
    assert line in card.state(s) and line not in card.state(s)


def test_a_proven_check_closes_the_step_and_makes_reflect_due(tmp_path, monkeypatch):
    calls = recorded(monkeypatch)
    s = sensed(tmp_path); s.step = 5; s.texts = ["PROF. OAK: Hello there!"]
    write_plan(s, [step("g1", "Meet Oak", "Oak speaks", "doing")])
    refl = quiet(s)
    refl.after(s, decision(check={"done": [{"id": "g1", "quote": "PROF. OAK: Hello there!"}]}))
    assert plan_of(s)["steps"][0]["status"] == "done" and s.plan_news == []
    refl.before(None, s, rv())
    assert calls == ["step g1 done"]


def test_a_failed_step_makes_reflect_due_and_is_kept_with_its_why(tmp_path, monkeypatch):
    calls = recorded(monkeypatch)
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [step("g1", "Enter the gym", "gym door opens", "doing")])
    refl = quiet(s)
    refl.after(s, decision(check={"failed": [{"id": "g1", "why": "the door is locked"}]}))
    refl.before(None, s, rv())
    failed = plan_of(s)["steps"][0]
    assert (failed["status"], failed["why"], failed["tries"]) == ("failed", "the door is locked", 1) and calls == ["step g1 failed"]


def test_a_failed_step_re_added_unchanged_after_two_failures_is_dropped_and_a_new_reason_is_kept(tmp_path):
    s = sensed(tmp_path)
    write_plan(s, [], failed={"enter the gym": ["the door is locked", "still locked"]})
    dropped = {"episode": "Tried the gym again.", "steps": [{"id": "g2", "text": "Enter  the GYM", "done": {"text": "inside"}, "status": "todo"}]}
    kept = {"episode": "Tried the gym again.", "steps": [{"id": "g2", "text": "Enter the gym", "done": {"text": "inside"}, "status": "todo", "why": "find the key first"}]}
    reflect.reflect(StubModel([reply(dropped)]), s, "step g1 failed")
    assert plan_of(s)["steps"] == [] and 'Step "Enter  the GYM" was dropped' in s.plan_news[0]
    reflect.reflect(StubModel([reply(kept)]), s, "step g1 failed")
    assert [st["id"] for st in plan_of(s)["steps"]] == ["g2"]


def test_nine_unsummarised_action_lines_make_reflect_due_and_one_episode_takes_them_off_the_actor_state(tmp_path):
    s = sensed(tmp_path); s.step = 9
    for i in range(9): s.journal.close(s.journal.open(i, f"explore {i}", "n"), wake="finished", effects=["view_scrolled"], outcome="o")
    model = StubModel([reply({"episode": "Walked around the north edge; nothing new.", "steps": []})])
    quiet(s).before(model, s, rv())
    assert model.calls == 1 and s.rolled == 9
    assert reflect.episodes(s.map.folder) == [{"text": "Walked around the north edge; nothing new.", "place": s.map.area, "step": 9, "from": 1, "to": 9}]
    assert "Last actions:" not in card.state(s) and "Walked around" not in card.state(s)  # episodes are the planner's: the actor's state shows neither


def test_a_malformed_reflect_reply_changes_nothing(tmp_path):
    s = sensed(tmp_path)
    write_plan(s, [step("g1", "Meet Oak", "Oak speaks", "doing")])
    reflect.reflect(StubModel([reply({"episode": 3, "steps": []})]), s, "run start")
    assert plan_of(s)["steps"][0]["status"] == "doing" and reflect.episodes(s.map.folder) == [] and s.rolled == 0


def test_reflect_rewrites_the_notes_from_the_reply_and_keeps_the_place_of_their_first_source(tmp_path):
    s = sensed(tmp_path)
    notes.add(s, "Oak is north of Pallet", 1); notes.add(s, "Oak lives north", 2)
    model = StubModel([reply({"episode": "Asked around.", "steps": [], "notes": [{"text": "Oak is north of Pallet Town", "from": [1, 2]}]})])
    reflect.reflect(model, s, "a new area")
    rows = notes.load(s.map.folder)
    assert [(r["text"], r["place"], r["step"]) for r in rows] == [("Oak is north of Pallet Town", s.map.area, 1)]


def test_a_done_test_closes_by_place_only_when_it_is_an_arrival():
    from player.reflect import holds
    assert holds("arrive in a place named PALLET TOWN", [], "PALLET TOWN")
    assert not holds("a text from OAK in PALLET TOWN", [], "PALLET TOWN")


def typed(sid, text, done, status="doing", **extra): return {"id": sid, "text": text, "done": done, "status": status, "parent": None, "tries": 0, "since": 0, **extra}
def test_a_new_place_step_closes_only_when_the_player_enters_an_area_it_did_not_know(tmp_path):
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [typed("g1", "Leave this place", {"new_place": True}, areas=[s.map.area], opened=5)])
    refl = quiet(s)
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"
    s.map.areas["a9"] = _Area("a9"); s.map.area = "a9"
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "done" and s.plan_news == ["Done: g1 (you reached a new place)"]


def test_a_place_named_step_closes_when_the_area_or_region_name_has_the_words(tmp_path):
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [typed("g1", "Reach Pallet", {"place_named": "pallet"})])
    refl = quiet(s)
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"
    s.map.areas[s.map.area].names[tuple(s.map.pos)] = "PALLET TOWN"
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "done" and s.plan_news == ["Done: g1 (you reached pallet)"]


def test_a_text_step_closes_only_on_a_text_read_after_it_began(tmp_path):
    s = sensed(tmp_path); s.step = 5
    s.texts = ["PROF. OAK: COME TO MY LAB!"]  # read before the step began
    write_plan(s, [typed("g1", "Hear from Oak", {"text": "COME TO MY LAB"}, since=1)])
    refl = quiet(s)
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"
    s.texts = [*s.texts, "PROF. OAK: COME TO MY LAB!"]
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "done"


def test_an_edge_step_closes_on_an_exit_cut_off_that_side_after_it_opened(tmp_path, monkeypatch):
    from player.map import Edge
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [typed("g1", "Walk off the north edge", {"edge": "north"}, opened=5)])
    s.map.frontier = lambda: {"UP": [(1, (0, 0), "UP")]}
    refl = quiet(s)
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"
    s.map.edges[(s.map.area, (0, 0), "UP")] = Edge(s.map.area, (0, 0), "UP", step=4, to_area="a9", to_pos=(0, 0))  # cut before the step opened
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"
    s.map.edges[(s.map.area, (0, 0), "UP")].step = 6  # cut after it opened
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "done" and s.plan_news == ["Done: g1 (you walked off the north edge)"]


def test_an_edge_step_does_not_close_just_because_nothing_untried_is_left_that_way(tmp_path):
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [typed("g1", "Find the south side", {"edge": "south"}, opened=5)])
    s.map.frontier = lambda: {}  # indoors with nothing ever south: not an edge walked off
    quiet(s).after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"


def test_a_left_place_step_closes_when_the_player_is_no_longer_in_that_area(tmp_path):
    s = sensed(tmp_path); s.step = 5
    write_plan(s, [typed("g1", "Leave the house", {"left_place": s.map.area})])
    refl = quiet(s)
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "doing"
    s.map.areas["a9"] = _Area("a9"); s.map.area = "a9"
    refl.after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "done"


def stall_to(s, refl, last):
    """Decisions 1..last with nothing new, each checked by the reflector's after."""
    for n in range(1, last + 1):
        s.step = n; refl.after(s, None)


def test_a_doing_step_with_every_action_skipped_fails_with_that_reason(tmp_path):
    s = sensed(tmp_path)
    write_plan(s, [typed("g1", "Walk to the gate", {"place_named": "gate"}, opened=1)])
    for i in range(reflect.STALL): s.journal.close(s.journal.open(i, "walk", "n"), wake="skipped", effects=[], outcome="no change")
    refl = quiet(s)
    stall_to(s, refl, reflect.STALL + 1)
    step = plan_of(s)["steps"][0]
    assert (step["status"], step["why"]) == ("failed", "all actions skipped")
    assert any("stalled: all actions skipped" in d for d in refl.due)


def test_a_circle_between_two_areas_asks_reflect_once_for_that_pair(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.areas["a2"] = _Area("a2"); s.step = 5  # step 1 is the run start, a trigger of its own
    calls = recorded(monkeypatch); refl = quiet(s)
    s.map.circling = lambda: ("a1", "a2", 4)
    refl.before(None, s, rv())
    refl.before(None, s, rv())  # the same tail: not asked again
    assert len(calls) == 1 and calls[0].startswith("going in circles between a1") and "4 visits" in calls[0] and "fail the current step" in calls[0]
    s.map.circling = lambda: None
    refl.before(None, s, rv())
    s.map.circling = lambda: ("a1", "a2", 4)
    refl.before(None, s, rv())
    assert len(calls) == 2


def test_a_stalled_step_names_the_circling_when_the_map_shows_it(tmp_path):
    s = sensed(tmp_path)
    write_plan(s, [typed("g1", "Walk to the gate", {"place_named": "gate"}, opened=1)])
    s.map.circling = lambda: ("(3,4)", "(3,5)", 4)
    stall_to(s, quiet(s), reflect.STALL + 1)
    assert plan_of(s)["steps"][0]["why"] == "circling between (3,4) and (3,5)"


def test_a_stalled_step_with_actions_that_ran_fails_for_no_new_cells(tmp_path):
    s = sensed(tmp_path)
    write_plan(s, [typed("g1", "Walk to the gate", {"place_named": "gate"}, opened=1)])
    for i in range(reflect.STALL): s.journal.close(s.journal.open(i, "walk", "n"), wake="finished", effects=[], outcome="o")
    stall_to(s, quiet(s), reflect.STALL + 1)
    assert plan_of(s)["steps"][0]["why"] == "no new cells"


def test_reflect_stores_a_typed_done_with_the_areas_known_when_the_step_began(tmp_path):
    s = sensed(tmp_path); s.step = 4
    reply_steps = [{"id": "g1", "text": "Leave", "done": {"new_place": True}, "status": "doing"}]
    reflect.reflect(StubModel([reply({"episode": "Looked.", "steps": reply_steps})]), s, "run start")
    st = plan_of(s)["steps"][0]
    assert st["done"] == {"new_place": True} and st["areas"] == sorted(s.map.areas) and st["opened"] == 4


def test_an_old_plan_with_a_done_when_string_still_loads_and_shows_its_test(tmp_path):
    s = sensed(tmp_path)
    write_plan(s, [step("g1", "Meet Oak", "Oak speaks", "doing")])
    assert reflect.plan_lines(plan_of(s))[1].endswith("(done when: Oak speaks)")


def asked(monkeypatch):
    """reflect's model call replaced by a recorder: the images and user text of the call. The reply is None, so reflect changes nothing."""
    got = {}
    def ask(model, role, system, user, images=(), schema=None, **options): got.update(user=user, images=list(images))
    monkeypatch.setattr(reflect, "_ask", ask)
    return got


def test_a_rewritten_todo_step_keeps_the_areas_it_began_with_and_closes_on_the_next_new_area(tmp_path):
    s = sensed(tmp_path); s.step = 4
    first = {"id": "g1", "text": "Leave", "done": {"new_place": True}, "status": "todo"}
    reflect.reflect(StubModel([reply({"episode": "Looked.", "steps": [first]})]), s, "run start")
    s.map.areas["a9"] = _Area("a9"); s.step = 6  # a place found after the step was written
    reflect.reflect(StubModel([reply({"episode": "Looked again.", "steps": [first]})]), s, "step g1 done")
    assert plan_of(s)["steps"][0]["areas"] == [s.map.area] and plan_of(s)["steps"][0]["opened"] == 4
    s.map.area = "a9"; quiet(s).after(s, None)
    assert plan_of(s)["steps"][0]["status"] == "done" and s.plan_news == ["Done: g1 (you reached a new place)"]


def test_a_new_left_place_step_for_a_place_already_left_is_refused_with_the_news_line(tmp_path):
    s = sensed(tmp_path); left = s.map.area
    s.map.areas["a9"] = _Area("a9"); s.map.area = "a9"
    model = StubModel([reply({"episode": "Went out.", "steps": [{"id": "g1", "text": "Leave the house", "done": {"left_place": left}, "status": "todo"}]})])
    reflect.reflect(model, s, "a new area")
    assert plan_of(s)["steps"] == [] and s.plan_news == ['Step "Leave the house" was not added: its test already holds.']


def test_reflect_sends_the_picture_when_the_state_has_one(tmp_path, monkeypatch):
    got = asked(monkeypatch)
    s = sensed(tmp_path); pic = object(); s.picture = pic
    reflect.reflect(None, s, "run start")
    assert got["images"] == [pic]


def test_reflect_sends_no_picture_when_the_state_has_none(tmp_path, monkeypatch):
    got = asked(monkeypatch)
    s = sensed(tmp_path)
    reflect.reflect(None, s, "run start")
    assert got["images"] == []


def test_reflect_tells_the_planner_where_it_is_and_each_place_visited_once(tmp_path, monkeypatch):
    got = asked(monkeypatch)
    s = sensed(tmp_path); first = s.map.area
    s.map.areas["a9"] = _Area("a9"); s.map.area = "a9"
    s.map.visits = [(1, first), (3, "a9"), (4, first)]
    reflect.reflect(None, s, "a new area")
    lines = got["user"].split("\n")
    assert lines[2] == f"Where: {s.map.describe('a9', s.map.pos)}"
    assert f"Places visited: {first} ({s.map.describe(first)}), a9 ({s.map.describe('a9')})" in lines
    assert lines[3].startswith("Places visited:")
