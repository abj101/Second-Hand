"""Bench scenarios: a saved emulator state, a goal in game words, and a success test read from RAM (evaluator only)."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    id: str
    state: str          # checkpoint pyboy.state under runs/
    goal: str           # what the agent is told, as game text would put it
    success: dict       # tested against scripts/truth_pokered.read(env)
    max_decisions: int


SCENARIOS = [
    Scenario("s0_boot", "", "Make progress in the game.", {"map": 38, "map_h_gt": 0}, 30),  # state "": power-on, then run._boot; success: the first world screen (a map is loaded)
    Scenario("s1_bedroom", "bench_states/first_world.state",  # made by scripts/make_bedroom_state.py from v3_ladder_fixm_s1
             "Make progress in the game.", {"map": 37}, 50),
    Scenario("s2_house_to_lab", "m1_r38_boot/checkpoint/000095/pyboy.state",
             "Mom said: PROF. OAK, next door, is looking for you.", {"map": 40}, 40),
    Scenario("s2b_downstairs", "m1_r38_boot/checkpoint/000095/pyboy.state",
             "Make progress in the game.", {"map": 40}, 60),
    Scenario("s3_town_to_lab", "m1_r39_boot/checkpoint/000060/pyboy.state",
             "Mom said: PROF. OAK, next door, is looking for you.", {"map": 40}, 35),
    Scenario("s3_oak_choose", "v3_ladder_v3all_s1/checkpoint/000065/pyboy.state",  # inside Oak's lab, Oak has just said "Don't go away yet!" (read-only run folder: only read)
             "Make progress in the game.", {"party_gt": 0}, 30),
    Scenario("s4_pick_starter", "m1_r39_boot/checkpoint/000100/pyboy.state",
             "PROF. OAK said: choose one of the POKéMON on the table.", {"party_gt": 0}, 40),
    Scenario("s5_leave_lab_north", "m1_r39_boot/checkpoint/000180/pyboy.state",
             "You have your first POKéMON. Leave the lab, then leave town by the road to the north.", {"map": 12}, 30),
    Scenario("s6_route1_to_city", "m1_r39_boot/checkpoint/000245/pyboy.state",
             "The sign said: ROUTE 1, PALLET TOWN - VIRIDIAN CITY. Travel to VIRIDIAN CITY.", {"map": 1}, 50),
    Scenario("s7_route1_trees", "m1_r39_boot/checkpoint/000260/pyboy.state",
             "The sign said: ROUTE 1, PALLET TOWN - VIRIDIAN CITY. Travel to VIRIDIAN CITY.", {"map": 12, "y_le": 18, "or_map": 1}, 25),
    Scenario("s8_wild_battle", "m1_r39_boot/checkpoint/000235/pyboy.state",
             "A wild POKéMON appeared. Win the battle or run away.", {"battle": 0}, 15),
    Scenario("s9_city_shop", "m1_r35_heading/checkpoint/000305/pyboy.state",
             "Find the POKé MART (the shop) in this city and go inside.", {"map": 42}, 30),
]
BY_ID = {s.id: s for s in SCENARIOS}


def succeeded(truth: dict, spec: dict) -> bool:
    if "or_map" in spec and truth.get("map") == spec["or_map"]: return True
    if "map" in spec and truth.get("map") != spec["map"]: return False
    if "map_h_gt" in spec and not truth.get("map_h", 0) > spec["map_h_gt"]: return False
    if "party_gt" in spec and not truth.get("party", 0) > spec["party_gt"]: return False
    if "y_le" in spec and not truth.get("y", 999) <= spec["y_le"]: return False
    if "battle" in spec and truth.get("battle") != spec["battle"]: return False
    return True
