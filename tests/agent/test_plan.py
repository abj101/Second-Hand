from types import SimpleNamespace

from agent.plan import Plan, REPLY, SCHEMA, SYSTEM, plan


class StubModel:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def ask(self, system, user, images, schema, *, role=""):
        self.calls.append((system, user, images, schema, role))
        return SimpleNamespace(data=self.data)


def notebook():
    return SimpleNamespace(render=lambda: "RENDERED NOTEBOOK")


def test_ops_and_why_pass_through_with_why_capped_at_200():
    ops = [{"op": "wat", "unvalidated": object()}]
    model = StubModel({"ops": ops, "why": "x" * 250})

    result = plan(model, "new text", notebook(), "map", ["sign"], ["wait"], "heard a clue")

    assert result == Plan(ops, "x" * 200)
    assert result.ops is ops
    assert model.calls[0][0] == SYSTEM
    assert model.calls[0][3] is SCHEMA
    assert model.calls[0][4] == "plan"


def test_non_list_ops_becomes_none():
    result = plan(StubModel({"ops": {"op": "add"}, "why": "because"}), "cycle", notebook(), "", [], [])

    assert result == Plan(None, "because")


def test_prompt_sections_are_ordered_and_have_no_chapter_or_log_history():
    model = StubModel({"ops": [], "why": "steady"})

    plan(model, "arrived", notebook(), "MAP", ["SCREEN"], ["ACTION"], "EVIDENCE")

    prompt = model.calls[0][1]
    sections = (
        "Trigger: arrived", "RENDERED NOTEBOOK", "Evidence since last plan: EVIDENCE",
        "Map and memory: MAP", "Text on screen now: SCREEN", "Recent actions: ACTION", REPLY,
    )
    positions = [prompt.index(section) for section in sections]
    assert positions == sorted(positions)
    assert all(marker not in prompt.casefold() for marker in ("chapter", "notes", "log span"))


def test_system_is_bounded_and_uses_generic_game_language():
    assert SYSTEM.count(".") <= 10  # approved planner sentences add two periods
    assert all(term not in SYSTEM.casefold() for term in ("door", "window", "rug", "stairs", "oak", "mom", "next door"))
    assert "reopen" in SCHEMA["properties"]["ops"]["items"]["properties"]["op"]["enum"] and "story" not in SCHEMA["properties"]["ops"]["items"]["properties"]["op"]["enum"]
    assert "belie" not in (SYSTEM + REPLY).casefold() and "because" not in SCHEMA["properties"]["ops"]["items"]["properties"]
    assert SCHEMA["required"] == ["ops", "why"]
    assert SCHEMA["properties"]["why"]["maxLength"] == 200
    assert SCHEMA["properties"]["ops"]["items"]["properties"]["target"] == {"type": "string"}
    assert "top, target, done and drop take an open quest key" in REPLY.casefold()


def test_empty_lessons_keep_prompt_identical_and_active_lessons_follow_map(tmp_path):
    import json
    from agent.lessons import Lessons
    base, empty = StubModel({}), StubModel({})
    args = ("trigger", notebook(), "MAP", ["SCREEN"], ["ACTION"], "EVIDENCE")
    missing = Lessons(tmp_path / "missing.jsonl").render()
    inactive_path = tmp_path / "inactive.jsonl"
    inactive_path.write_text(json.dumps({"id": "l1", "text": "candidate", "status": "candidate"}) + "\n", encoding="utf-8")
    inactive = Lessons(inactive_path).render()
    plan(base, *args)
    plan(empty, *args, lessons=missing)
    inactive_model = StubModel({}); plan(inactive_model, *args, lessons=inactive)
    assert base.calls[0][1] == empty.calls[0][1] == inactive_model.calls[0][1]
    active = StubModel({})
    plan(active, *args, lessons="l1: Wait for a sign")
    prompt = active.calls[0][1]
    assert prompt.index("Map and memory: MAP") < prompt.index("Lessons (your own earlier play; may be wrong; screen wins): l1") < prompt.index("Text on screen now: SCREEN")


def test_planner_prompt_supports_game_objectives_and_reached_quests():
    assert "when a quest's target is reached" in SYSTEM
    assert "an objective: add it with op objective citing its t-keys" in SYSTEM
    assert 'add|objective' in REPLY and '"for":"objective key"' in REPLY
    props = SCHEMA["properties"]["ops"]["items"]["properties"]
    assert "objective" in props["op"]["enum"]
    assert props["for"] == {"type": "string", "maxLength": 8}


def test_planner_prompt_explains_heard_speakers_and_map_letters():
    assert "Heard here lists speakers no thing here carries yet; when the map shows which character spoke, name it (op name, key its letter, citing the t-key)." in SYSTEM
    assert "When you retarget a quest, give its new text too if the old text names another place or thing." in SYSTEM
    assert "A thing's said: keys are the game text it showed when you talked to it." in SYSTEM


def test_quest_steps_prompt_and_schema_are_enabled_only_on_request():
    sentence = "A quest may carry steps: an ordered list of short outcomes, each with a done_when you could see on screen; give steps when a quest needs more than one outcome, and rewrite the remaining ones with op steps when a step fails."
    plain, enabled = StubModel({"ops": [], "why": ""}), StubModel({"ops": [], "why": ""})
    args = ("trigger", notebook(), "MAP", ["SCREEN"], ["ACTION"])
    plan(plain, *args)
    plan(enabled, *args, quest_steps=True)
    assert plain.calls[0][0] == SYSTEM and plain.calls[0][1].endswith(REPLY) and plain.calls[0][3] is SCHEMA
    system, prompt, _, schema, _ = enabled.calls[0]
    assert system.endswith(sentence)
    assert '"op":"add|objective|done|drop|reopen|top|target|name|steps"' in prompt
    assert '"steps":[{"goal":"...","done_when":"..."}]' in prompt
    assert prompt.endswith("; steps (on add or op steps) is the ordered remaining outcomes")
    props = schema["properties"]["ops"]["items"]["properties"]
    assert "steps" in props["op"]["enum"] and props["steps"]["maxItems"] == 6
    assert "name's key is a map letter or label" in REPLY
    assert "name's key is a map letter or label; target may carry text, the quest's new wording" in REPLY
