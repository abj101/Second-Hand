import json

from player.menus import Menus, norm


def test_a_menu_keeps_its_id_whatever_digits_or_noise_and_new_text_gets_the_next_id():
    m = Menus()
    assert norm("SCRATCH 35/35") == norm("SCRATCH 34/35") == "SCRATCH"
    assert m.ident(["FIGHT PKMN", "ITEM RUN"]) == m.ident(["FIGHT PKMN ", "ITEM RUN?"]) == "m1"
    assert m.ident(["SCRATCH 35/35", "GROWL"]) == "m2" and m.ident(["", "??"]) is None


def test_presses_are_tallied_and_menu_a_and_b_outcomes_recorded_and_logged(tmp_path):
    m = Menus(tmp_path / "menus.jsonl")
    m.note("menu", "m1", "FIGHT", "A", "menu", "m2", "opened", 3)
    m.note("menu", "m2", "SCRATCH", "B", "menu", "m1", "changed screen", 4)
    m.note("menu", "m1", "FIGHT", "DOWN", "menu", "m1", "moved the cursor", 5)
    m.note("world", None, None, "UP", "world", None, "moved", 6)
    assert m.rec[("m1", "FIGHT")]["opened m2"] == 1 and m.rec[("m2", "B")]["back to m1"] == 1 and ("m1", "DOWN") not in m.rec
    assert m.press[("menu", "DOWN")]["moved the cursor"] == 1 and m.press[("world", "UP")]["moved"] == 1
    rows = [json.loads(l) for l in (tmp_path / "menus.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 4 and rows[0]["outcome"] == "opened m2" and rows[3]["outcome"] is None
