from types import SimpleNamespace

from player.decide import CONTROL, REMINDER, FORM, MEANS, GAME_BRIEF, LIST_SYSTEM, OFFER, VERBS, Decision, act_list, game_brief, schema, system
from tests.agent.fakes import StubModel


def reply(data, ms=5.0):
    return SimpleNamespace(data=data, ms=ms)


def good(**extra):
    return {"do": 2, "note": "walk toward the door", **extra}


def test_an_unknown_game_gets_no_brief_and_the_brief_matches_case_insensitively():
    assert game_brief("Pokemon red") == GAME_BRIEF
    assert game_brief("Zelda") == "" and game_brief("") == ""


def test_a_list_reply_keeps_its_valid_actions_normalised_in_order_and_drops_the_malformed_one():
    actions = [{"do": "walk_to", "x": 3, "y": 4, "extra": 1}, {"do": "step", "dir": "UP", "n": 12}, {"do": "press", "keys": ["A"]}]
    result = act_list(StubModel([reply({"note": "go north", "actions": actions})]), "state")
    assert result.actions == [{"do": "walk_to", "x": 3, "y": 4}, {"do": "step", "dir": "UP", "n": 9}]
    assert result.note == "go north"


def test_a_list_reply_with_no_valid_action_is_retried_once_with_the_problem_then_gives_up():
    seen = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            seen.append(user); return super().ask(system, user, images, schema, role=role)

    model = Recording([reply({"note": "x", "actions": [{"do": "fly"}]}), reply({"note": "x", "actions": "walk"})])
    assert act_list(model, "state") is None
    assert model.calls == 2 and seen[0] == "state" and seen[1].startswith("state\n") and "actions must be" in seen[1]


def test_act_list_puts_the_action_reference_in_the_system_prompt_and_not_in_the_state():
    sent = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            sent.extend([system, user]); return super().ask(system, user, images, schema, role=role)

    act_list(Recording([reply({"note": "n", "actions": [{"do": "explore"}]})]), "the state")
    assert FORM["walk_to"] in sent[0] and FORM["walk_to"] not in sent[1]


def test_the_go_and_recall_actions_are_dropped_as_malformed_and_the_prompt_names_neither():
    result = act_list(StubModel([reply({"note": "x", "actions": [{"do": "go", "place": "a3"}, {"do": "recall", "query": "oak"}, {"do": "explore"}]})]), "state")
    assert result.actions == [{"do": "explore"}]
    assert "recall" not in LIST_SYSTEM and "go place" not in LIST_SYSTEM


def test_the_list_prompt_has_no_plan_reads_the_plain_screen_and_keeps_its_own_goal():
    assert "plan step" not in LIST_SYSTEM and not {"for", "check"} & set(schema()["properties"])
    assert "nobody else names them for you" in LIST_SYSTEM and "You keep your own goal" in LIST_SYSTEM


def test_a_list_reply_carries_its_own_goal_and_place_name():
    d = act_list(StubModel([reply({"note": "x", "actions": [{"do": "explore"}], "goal": " Pick a ball ", "place_name": "Oak's lab"})]), "state")
    assert (d.goal, d.place_name) == ("Pick a ball", "Oak's lab") and {"goal", "place_name"} <= set(schema()["properties"])


def test_the_pokemon_red_brief_tells_the_player_to_pick_a_listed_name_at_the_name_prompt():
    assert "pick any of the names listed in the menu (not NEW NAME)" in game_brief("Pokémon Red")


def test_the_game_brief_names_no_button():
    assert not any(b in GAME_BRIEF.split() for b in ("A", "B", "START", "SELECT")) and "UP" not in GAME_BRIEF


def test_an_explore_action_keeps_a_stripped_place_and_a_known_side():
    from player.decide import _action
    assert _action({"do": "explore"}) == {"do": "explore"}
    assert _action({"do": "explore", "place": " a4 ", "side": "north"}) == {"do": "explore", "place": "a4", "side": "north"}
    assert _action({"do": "explore", "side": "up"}) == {"do": "explore"}


def test_the_user_briefing_goes_in_the_system_prompt_after_the_game_notes():
    sent = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            sent.append(system); return super().ask(system, user, images, schema, role=role)

    act_list(Recording([reply({"note": "n", "actions": [{"do": "explore"}]})]), "the state", game="Pokemon Red", brief="Controls:\nSELECT: not used.\n")
    assert sent[0].index(GAME_BRIEF) < sent[0].index("Your user's briefing") < sent[0].index("SELECT: not used.")
    act_list(Recording([reply({"note": "n", "actions": [{"do": "explore"}]})]), "the state", brief="  ")
    assert "briefing" not in sent[1]


def test_the_press_action_is_gone_and_the_named_controls_are_the_verbs_of_the_offer():
    from player.decide import _action
    assert "press" not in VERBS and "press" not in FORM and _action({"do": "press", "keys": ["A"]}) is None
    assert CONTROL == {"confirm": "A", "back": "B", "open_menu": "START", "swap": "SELECT"}
    assert set(VERBS) == {v for vs in OFFER.values() for v in vs} and {"confirm", "back", "open_menu", "swap", "scroll"} <= set(VERBS)
    assert _action({"do": "confirm"}) == {"do": "confirm"} and _action({"do": "open_menu"}) == {"do": "open_menu"}


def test_scroll_needs_a_direction_of_up_or_down():
    from player.decide import _action
    assert _action({"do": "scroll", "dir": "DOWN"}) == {"do": "scroll", "dir": "DOWN"}
    assert _action({"do": "scroll", "dir": "LEFT"}) is None and _action({"do": "scroll"}) is None


def test_each_screen_offers_its_own_actions_in_the_prompt_and_no_other():
    world, menu, grid = system("world"), system("menu"), system("grid")
    assert FORM["walk_to"] in world and FORM["explore"] in world and FORM["confirm"] in world and FORM["pick"] not in world
    assert FORM["pick"] in menu and FORM["scroll"] in menu and FORM["walk_to"] not in menu and FORM["walk_to"] not in grid
    assert FORM["type"] in grid and FORM["pick"] not in grid
    assert all(FORM[v] in system(s) and MEANS[v] in system(s) for s, vs in OFFER.items() for v in vs)


def _forms(s):
    """[(action, its argument schemas)] of a reply schema; every argument of a form must be required."""
    forms = s["properties"]["actions"]["items"]["anyOf"]
    assert all(set(f["required"]) == set(f["properties"]) for f in forms)
    return [(f["properties"]["do"]["enum"][0], {k: v for k, v in f["properties"].items() if k != "do"}) for f in forms]


def test_a_menu_has_no_walk_to_and_its_row_enum_is_the_rows_it_offers():
    forms = _forms(schema("menu", ["FIGHT", "ITEM", "FIGHT"]))
    assert [v for v, _ in forms] == ["pick", "scroll", "back", "swap"]
    assert dict(forms)["pick"] == {"row": {"enum": ["FIGHT", "ITEM"]}} and dict(forms)["scroll"] == {"dir": {"enum": ["UP", "DOWN"]}}
    assert dict(_forms(schema("menu")))["pick"] == {"row": {"type": "string"}}


def test_a_world_schema_gives_each_action_exactly_its_own_arguments():
    num, dirs = {"type": "integer"}, {"enum": ["UP", "DOWN", "LEFT", "RIGHT"]}
    forms = _forms(schema("world", (), ["a1", "a1"], ["+1", "p2"]))
    assert ("walk_to", {"mark": {"enum": ["+1", "p2"]}}) in forms and ("walk_to", {"x": num, "y": num}) in forms
    assert ("step", {"dir": dirs, "n": num}) in forms  # a step without n was an invalid reply (long_2 stopped on three of them)
    assert ("explore", {"side": {"enum": ["north", "east", "south", "west"]}}) in forms  # "explore south" had no form but step DOWN
    assert ("explore", {}) in forms and ("explore", {"place": {"enum": ["a1"]}}) in forms and ("confirm", {}) in forms
    assert [v for v, _ in _forms(schema("world"))] == ["walk_to", "step", "use", "explore", "explore", "confirm", "back", "open_menu"]


def test_the_act_list_sends_the_schema_of_its_screen():
    sent = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            sent.append(schema); return super().ask(system, user, images, schema, role=role)

    act_list(Recording([reply({"note": "n", "actions": [{"do": "pick", "row": "ITEM"}]})]), "the state", screen="menu", rows=["ITEM"])
    assert dict(_forms(sent[0]))["pick"] == {"row": {"enum": ["ITEM"]}}


def test_a_due_reminder_asks_for_the_reason_then_the_answer_and_its_sentence_and_nothing_else_asks_for_it():
    sent = []

    class Recording(StubModel):
        def ask(self, system, user, images, schema, role=None):
            sent.append((system, schema)); return super().ask(system, user, images, schema, role=role)

    d = act_list(Recording([reply({"reminder_seen": "the shop is in sight", "reminder": "working on it with these actions", "note": "n", "actions": [{"do": "explore"}]})]), "the state", ask_done=True)
    (system_on, schema_on), = sent
    assert d.reminder == "doing it now" and schema_on["required"] == ["reminder_seen", "reminder", "note", "actions"] and list(schema_on["properties"])[:2] == ["reminder_seen", "reminder"]
    assert schema_on["properties"]["reminder"] == {"enum": ["not carried out yet", "working on it with these actions", "carried out: the state shows it done"]}
    assert system_on.endswith(REMINDER) and REMINDER.strip().startswith('A Reminder line')
    sent.clear()
    d = act_list(Recording([reply({"note": "n", "actions": [{"do": "explore"}]})]), "the state")
    (system_off, schema_off), = sent
    assert d.reminder is None and schema_off["required"] == ["note", "actions"] and "reminder" not in schema_off["properties"]
    assert REMINDER not in system_off and system_off == system("world") and schema_off == schema()
