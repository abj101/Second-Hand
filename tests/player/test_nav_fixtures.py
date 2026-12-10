"""Navigation failure cases cut from real runs. Each test fails today and is xfail(strict=True) until its phase lands; a fix that makes one pass flips it to XPASS, which fails the suite, so the marker must come off then."""
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from player import act, card, reflect
from player.map import Map, _Area
from tests.agent.fakes import StubModel
from tests.player.screens import Script, sensed, view

FIXTURES = Path(__file__).parent / "fixtures"


def reply(data): return SimpleNamespace(data=data, ms=5.0)


class Recording(StubModel):
    """StubModel that also keeps every prompt it was asked with, so a test can read what the model saw."""
    def __init__(self, replies):
        super().__init__(replies); self.sent = []
    def ask(self, *args, **kwargs):
        self.sent.append(repr((args, kwargs))); return super().ask(*args, **kwargs)


def test_the_decide_and_reflect_prompts_carry_the_game_brief_and_no_lore(tmp_path):
    from player.decide import GAME_BRIEF  # missing today

    from player import decide
    base = decide._system("base", "Pokémon Red")
    assert GAME_BRIEF in base and "places, people and story" not in base

    model = Recording([reply({"episode": "Started in the house.", "steps": []})])
    s = sensed(tmp_path)
    reflect.reflect(model, s, "start", "Pokémon Red")
    sent = "".join(model.sent)
    assert GAME_BRIEF in sent and "places, people" not in sent


def test_walk_to_a_wall_cell_walks_beside_it_and_says_beside(tmp_path, monkeypatch):
    s = sensed(tmp_path)
    # target (0,-2) is a wall: the walk goes up one cell, then bumps it
    env = Script(s, [view(pos=(0, 0)), view(pos=(0, -1)), view(pos=(0, -1))], ["moved", "blocked"]).patch(monkeypatch)
    out = act.run_actions(env, s, [{"do": "walk_to", "x": 0, "y": -2}])
    text, wake, line = out[0]
    assert wake is not None and "beside" in line
    dx, dy = s.map.pos[0] - 0, s.map.pos[1] - (-2)
    assert abs(dx) + abs(dy) == 1  # stands next to the target


def test_the_house_door_that_leads_back_to_pallet_is_marked_as_the_way_you_came_in(tmp_path):
    # Fixture: m4_free30's map at decision 28. a1 is Pallet (where the run started), a2 is house 1F; the player just came back into the house through its door, the 4th crossing in 4 decisions.
    shutil.copy(FIXTURES / "pingpong" / "map.json", tmp_path / "map.json")
    s = sensed(tmp_path)
    s.map = Map.load(tmp_path, "restore", folder=tmp_path / "memory", looks=s.looks)
    s.map.pos = next(iter(s.map.arrivals("a2")))
    s.map.visits = [(25, "a1"), (26, "a2"), (27, "a1"), (28, "a2")]  # (decision, area id), newest last
    s.step = 28

    lines = card.state(s).splitlines()
    exit_lines = [l for l in lines if "back to" in l and "you came in here" in l]
    assert exit_lines, "no exit line says it leads back to where the player came from"

    circles = [l for l in lines if l.startswith("Going in circles:")]
    assert circles and "4" in circles[0]
    assert all(a in circles[0] or (s.map.areas[a].name or a) in circles[0] for a in ("a1", "a2"))  # both places, by id or by name

    where = next(l for l in lines if l.startswith("Where:"))
    assert where.strip() != "Where: a2." and ("way out" in where or s.map.areas["a2"].name)  # never a bare id


def test_a_step_done_by_new_place_closes_when_the_player_enters_an_unseen_area(tmp_path):
    s = sensed(tmp_path)  # starts in area a2
    reflect.save_plan(s.map.folder, {"goal": "Leave the house", "steps": [
        {"id": "g1", "text": "Leave this place", "status": "doing", "done": {"new_place": True}, "since": 0}], "failed": {}})
    s.map.areas["a9"] = _Area("a9")  # an area the map has never seen
    s.map.area = "a9"

    reflect.Reflector().after(s, None)

    step = next(st for st in reflect.load_plan(s.map.folder)["steps"] if st["id"] == "g1")
    assert step["status"] == "done"
    assert any(n.startswith("Done: g1") for n in s.plan_news)
