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
    assert "walk_to mark (or x y)" in sent[0] and "walk_to mark (or x y)" not in sent[1]


def test_a_list_reply_remember_is_optional_and_kept_at_most_100_characters():
    walk = [{"do": "explore"}]
    assert act_list(StubModel([reply({"note": "x", "actions": walk})]), "state").remember == ""
    kept = act_list(StubModel([reply({"note": "x", "actions": walk, "remember": "Oak is in the lab " * 9})]), "state")
    assert kept.remember == ("Oak is in the lab " * 9).strip()[:100]


def test_a_recall_action_keeps_its_stripped_query_and_drops_an_empty_one():
    result = act_list(StubModel([reply({"note": "x", "actions": [{"do": "recall", "query": "  oak  "}, {"do": "recall", "query": " "}]})]), "state")
    assert result.actions == [{"do": "recall", "query": "oak"}] and "recall" in LIST_SCHEMA["properties"]["actions"]["items"]["properties"]["do"]["enum"]

def test_the_list_prompt_has_no_plan_reads_the_plain_screen_and_keeps_its_own_goal():
    assert "plan step" not in LIST_SYSTEM and not {"for", "check"} & set(LIST_SCHEMA["properties"])
    assert "nobody else names them for you" in LIST_SYSTEM and "You keep your own goal" in LIST_SYSTEM


def test_a_list_reply_carries_its_own_goal_and_place_name():
    d = act_list(StubModel([reply({"note": "x", "actions": [{"do": "explore"}], "goal": " Pick a ball ", "place_name": "Oak's lab"})]), "state")
    assert (d.goal, d.place_name) == ("Pick a ball", "Oak's lab") and {"goal", "place_name"} <= set(LIST_SCHEMA["properties"])


def test_the_pokemon_red_brief_tells_the_player_to_pick_red_at_the_name_prompt():
    assert 'pick the row "RED"' in game_brief("Pokémon Red")


def test_a_walk_to_by_mark_and_a_go_to_place_are_well_formed_actions():
    from player.decide import _action
    assert _action({"do": "walk_to", "mark": " +1 "}) == {"do": "walk_to", "mark": "+1"}
    assert _action({"do": "go", "place": "a3"}) == {"do": "go", "place": "a3"} and _action({"do": "go"}) is None
