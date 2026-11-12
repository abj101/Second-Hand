from types import SimpleNamespace

from agent.predict import EFFECTS
from player.decide import SYSTEM, Decision, decide
from tests.agent.fakes import StubModel


def reply(data, ms=5.0):
    return SimpleNamespace(data=data, ms=ms)


def good(**extra):
    return {"do": 2, "note": "walk toward the door", "expect": "screen_changes", **extra}


def test_decide_retries_once_on_an_out_of_range_option_then_gives_up():
    model = StubModel([reply({**good(), "do": 9}), reply({**good(), "do": 9})])
    assert decide(model, "card", 3) is None
    assert model.calls == 2


def test_decide_retries_once_on_an_out_of_range_option_then_accepts_the_good_reply():
    model = StubModel([reply({**good(), "do": 9}), reply(good())])
    result = decide(model, "card", 3)
    assert isinstance(result, Decision)
    assert (result.do, result.expect, result.calls) == (2, "screen_changes", 2)
    assert result.ms == 10.0


def test_decide_rejects_an_expectation_outside_the_effect_names():
    model = StubModel([reply({**good(), "expect": "teleports"}), reply({**good(), "expect": "teleports"})])
    assert decide(model, "card", 3) is None
    assert model.calls == 2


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
    assert all(name in SYSTEM for name in EFFECTS)
