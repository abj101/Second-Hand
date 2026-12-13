import json

from player.menus import Menus, norm

BATTLE, BAG, MOVES = "battle", "bag", "moves"


def open_(m, a, row, b, rows_b, step=1):
    """An A on `row` of menu `a` opened menu `b`, which shows `rows_b`."""
    m.note("menu", a, row, "A", "menu", b, "opened", step, rows_after=rows_b)


def battle_menu(m):
    """The main battle menu opens the bag from ITEM and the moves from FIGHT; B from either goes back to the battle menu."""
    m.note("menu", BATTLE, "", "A", "menu", BATTLE, "nothing", 0, rows_after=["FIGHT", "ITEM", "RUN"])  # the battle menu as seen first
    open_(m, BATTLE, "ITEM", BAG, ["POTION", "ANTIDOTE"])
    m.note("menu", BAG, "POTION", "B", "menu", BATTLE, "changed screen", 2, rows_after=["FIGHT", "ITEM", "RUN"])
    open_(m, BATTLE, "FIGHT", MOVES, ["SCRATCH", "GROWL"], step=3)
    m.note("menu", MOVES, "SCRATCH", "B", "menu", BATTLE, "changed screen", 4, rows_after=["FIGHT", "ITEM", "RUN"])


def test_norm_drops_digits_punctuation_and_spaces():
    assert norm("SCRATCH 35/35") == norm("SCRATCH 34/35") == "SCRATCH"
    assert norm("  FIGHT ? ") == "FIGHT" and norm("??") == ""


def test_presses_are_tallied_and_menu_a_and_b_outcomes_recorded_and_logged(tmp_path):
    m = Menus(tmp_path / "menus.jsonl")
    m.note("menu", "m1", "FIGHT", "A", "menu", "m2", "opened", 3, rows_after=["SCRATCH"])
    m.note("menu", "m2", "SCRATCH", "B", "menu", "m1", "changed screen", 4)
    m.note("menu", "m1", "FIGHT", "DOWN", "menu", "m1", "moved the cursor", 5)
    m.note("world", None, None, "UP", "world", None, "moved", 6)
    assert m.rec[("m1", "FIGHT")]["opened m2"] == 1 and m.rec[("m2", "B")]["back to m1"] == 1 and ("m1", "DOWN") not in m.rec
    assert m.press[("menu", "DOWN")]["moved the cursor"] == 1 and m.press[("world", "UP")]["moved"] == 1
    rows = [json.loads(l) for l in (tmp_path / "menus.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4 and rows[0]["outcome"] == "opened m2" and rows[3]["outcome"] is None


def test_a_row_on_the_bag_is_picked_by_going_back_to_the_battle_menu_first():
    m = Menus()
    battle_menu(m)
    assert m.path(BAG, "FIGHT") == [("B", BATTLE)]  # B from the bag, then FIGHT is on the battle menu
    assert m.path(BATTLE, "SCRATCH") == [("FIGHT", MOVES)]  # FIGHT opens the moves, where SCRATCH is
    assert m.path(BATTLE, "NOPE") is None and m.path(BATTLE, "") is None


def test_a_row_that_ever_did_something_else_is_never_a_step():
    m = Menus()
    battle_menu(m)
    m.note("menu", BATTLE, "RUN", "A", "menu", "flee", "opened", 5, rows_after=["YES"])
    m.note("menu", BATTLE, "RUN", "A", "world", None, "changed place", 6)  # the same row once did something else
    assert all(row != "RUN" for row, _ in m.steps(BATTLE))
    assert m.path(BATTLE, "YES") is None


def test_a_loop_back_never_makes_a_menu_the_parent_of_the_menu_it_came_from():
    m = Menus()
    battle_menu(m)
    m.note("menu", MOVES, "GROWL", "A", "menu", BATTLE, "opened", 7, rows_after=["FIGHT", "ITEM", "RUN"])  # the battle menu again, from the moves
    assert m.parent[MOVES] == BATTLE and BATTLE not in m.parent


def test_reach_names_the_rows_of_menus_within_three_steps_and_not_the_menus_own_rows():
    m = Menus()
    battle_menu(m)
    assert set(m.reach(BATTLE)) == {"POTION", "ANTIDOTE", "SCRATCH", "GROWL"}  # the bag and the moves; FIGHT, ITEM and RUN are on the battle menu itself
    assert set(m.reach(BAG)) == {"FIGHT", "ITEM", "RUN", "SCRATCH", "GROWL"}  # the battle menu is one step back, the moves two


def test_a_way_of_more_than_three_menus_is_not_found():
    m = Menus()
    chain = ["ALPHA", "BETA", "GAMMA", "DELTA", "EPS"]
    for a, b in zip(chain, chain[1:]): open_(m, a, f"GO {a}", b, [f"ROW {b}"])
    assert m.path("ALPHA", "ROW DELTA") == [("GOALPHA", "BETA"), ("GOBETA", "GAMMA"), ("GOGAMMA", "DELTA")]
    assert m.path("ALPHA", "ROW EPS") is None


def test_another_run_loads_the_shared_file_and_save_adds_only_what_each_run_noted(tmp_path):
    shared = tmp_path / "menus" / "game.json"
    first = Menus(shared=shared)
    battle_menu(first)
    first.save()
    assert not (shared.parent / "game.json.tmp").exists()
    second = Menus(shared=shared)
    assert second.path(BAG, "FIGHT") == [("B", BATTLE)]  # learned by the first run, loaded at start
    open_(second, BATTLE, "ITEM", BAG, ["POTION", "ANTIDOTE"], step=9)
    second.save(); second.save()  # saving again with nothing new adds nothing
    rec = {(k, r, o): n for k, r, o, n in json.loads(shared.read_text(encoding="utf-8"))["rec"]}
    assert rec[(BATTLE, "ITEM", "opened bag")] == 2 and rec[(BATTLE, "FIGHT", "opened moves")] == 1
    assert Menus(shared=shared).rec[(BATTLE, "ITEM")]["opened bag"] == 2


def test_a_broken_shared_file_starts_empty_and_is_saved_over(tmp_path):
    shared = tmp_path / "game.json"
    shared.write_text("{not json", encoding="utf-8")
    m = Menus(shared=shared)
    assert m.rec == {} and m.rows == {}
    battle_menu(m); m.save()
    assert json.loads(shared.read_text(encoding="utf-8"))["rows"][BATTLE] == ["FIGHT", "ITEM", "RUN"]


def test_without_a_shared_file_save_does_nothing(tmp_path):
    m = Menus()
    battle_menu(m); m.save()
    assert list(tmp_path.iterdir()) == []
