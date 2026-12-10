from types import SimpleNamespace

from player.decide import GAME_BRIEF, LIST_SCHEMA, LIST_SYSTEM, SYSTEM, Decision, act_list, decide, game_brief
from tests.agent.fakes import StubModel


def reply(data, ms=5.0):
    return SimpleNamespace(data=data, ms=ms)


def good(**extra):
    return {"do": 2, "note": "walk toward the door", **extra}


def test_decide_retries_once_on_an_out_of_range_option_then_gives_up():
    model = StubModel([reply({**good(), "do": 9}), reply({**good(), "do": 9})])
    assert decide(model, "card", 3) is None
    assert model.calls == 2


def test_decide_retries_once_on_an_out_of_range_option_then_accepts_the_good_reply():
    model = StubModel([reply({**good(), "do": 9}), reply(good())])
    result = decide(model, "card", 3)
    assert isinstance(result, Decision)
    assert (result.do, result.calls) == (2, 2)
    assert result.ms == 10.0


def test_decide_truncates_a_long_note_and_keeps_at_most_six_valid_keys():
    keys = ["UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START"]
    result = decide(StubModel([reply(good(note="x" * 300, keys=keys))]), "card", 3)
    assert len(result.note) == 200 and result.keys == keys[:6]


def test_decide_sends_the_problem_back_in_the_retry_card():
    seen = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            seen.append(user); return super().ask(system, user, images, schema, role=role)

    decide(Recording([reply({**good(), "do": True}), reply(good())]), "card", 3)
    assert seen[0] == "card" and seen[1].startswith("card\n") and "option number" in seen[1]


def test_system_prompt_is_short_and_game_neutral():
    assert len(SYSTEM) < 600
    assert "expect" not in SYSTEM


def test_the_game_name_is_in_the_system_prompt_only_when_given():
    systems = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            systems.append(system); return super().ask(system, user, images, schema, role=role)

    decide(Recording([reply(good())]), "card", 3, game="Pokemon Red")
    decide(Recording([reply(good())]), "card", 3)
    named, plain = systems
    assert GAME_BRIEF in named and named.startswith(SYSTEM)
    assert plain == SYSTEM


def test_an_unknown_game_gets_no_brief_and_the_brief_matches_case_insensitively():
    assert game_brief("Pokemon red") == GAME_BRIEF
    assert game_brief("Zelda") == "" and game_brief("") == ""


def test_a_list_reply_keeps_its_valid_actions_normalised_in_order_and_drops_the_malformed_one():
    actions = [{"do": "walk_to", "x": 3, "y": 4, "extra": 1}, {"do": "step", "dir": "UP", "n": 12}, {"do": "press", "keys": ["Z"]}]
    result = act_list(StubModel([reply({"note": "go north", "actions": actions})]), "state")
    assert result.actions == [{"do": "walk_to", "x": 3, "y": 4}, {"do": "step", "dir": "UP", "n": 9}]
    assert (result.do, result.note, result.keys) == (0, "go north", [])


def test_a_list_reply_with_no_valid_action_is_retried_once_with_the_problem_then_gives_up():
    seen = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            seen.append(user); return super().ask(system, user, images, schema, role=role)

    model = Recording([reply({"note": "x", "actions": [{"do": "fly"}]}), reply({"note": "x", "actions": "walk"})])
    assert act_list(model, "state") is None
    assert model.calls == 2 and seen[0] == "state" and seen[1].startswith("state\n") and "actions must be" in seen[1]


def test_act_list_asks_with_the_list_schema_and_names_the_game_in_the_system_prompt():
    seen = {}

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            seen.update(system=system, schema=schema, role=role); return super().ask(system, user, images, schema, role=role)

    act_list(Recording([reply({"note": "n", "actions": [{"do": "explore"}]})]), "state", game="Pokemon Red")
    assert seen["schema"] is LIST_SCHEMA and seen["role"] == "decide" and GAME_BRIEF in seen["system"]
    assert LIST_SCHEMA["required"] == ["note", "actions"]


def test_act_list_puts_the_action_reference_in_the_system_prompt_and_not_in_the_state():
    sent = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            sent.extend([system, user]); return super().ask(system, user, images, schema, role=role)

    act_list(Recording([reply({"note": "n", "actions": [{"do": "explore"}]})]), "the state")
    assert "walk_to x y" in sent[0] and "walk_to x y" not in sent[1]


def test_a_list_reply_remember_is_optional_and_kept_at_most_100_characters():
    walk = [{"do": "explore"}]
    assert act_list(StubModel([reply({"note": "x", "actions": walk})]), "state").remember == ""
    kept = act_list(StubModel([reply({"note": "x", "actions": walk, "remember": "Oak is in the lab " * 9})]), "state")
    assert kept.remember == ("Oak is in the lab " * 9).strip()[:100]


def test_a_recall_action_keeps_its_stripped_query_and_drops_an_empty_one():
    result = act_list(StubModel([reply({"note": "x", "actions": [{"do": "recall", "query": "  oak  "}, {"do": "recall", "query": " "}]})]), "state")
    assert result.actions == [{"do": "recall", "query": "oak"}] and "recall" in LIST_SCHEMA["properties"]["actions"]["items"]["properties"]["do"]["enum"]

def test_a_list_reply_without_for_or_check_is_valid_and_has_no_plan_step(tmp_path):
    plain = act_list(StubModel([reply({"note": "x", "actions": [{"do": "explore"}]})]), "state")
    assert (plain.serves, plain.check) == ("", {})


def test_a_list_reply_names_the_plan_step_it_serves_and_its_ticks(tmp_path):
    data = {"note": "x", "actions": [{"do": "explore"}], "for": " g3 ", "check": {"done": [{"id": "g2", "quote": "OAK"}], "failed": [{"id": "g4", "why": "locked"}]}}
    result = act_list(StubModel([reply(data)]), "state")
    assert result.serves == "g3" and result.check == data["check"]
    assert {"for", "check"} <= set(LIST_SCHEMA["properties"]) and "check" in LIST_SYSTEM


def test_the_list_prompt_says_to_carry_out_the_doing_step_and_trust_the_measured_picture_and_where_line():
    assert "Carry out the plan's doing step; the planner changes the plan, not you." in LIST_SYSTEM
    assert "The picture and the Where line are measured: trust them over what you remember of the game." in LIST_SYSTEM
