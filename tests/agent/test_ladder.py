import json

from scripts import ladder


def _run(folder, rows):
    folder.mkdir(parents=True)
    base = {"map": 38, "party": 0, "badges": 0}
    (folder / "truth.jsonl").write_text("\n".join(json.dumps({"step": i, **base, **r}) for i, r in rows) + "\n", encoding="utf-8")
    return folder


def test_first_decisions_k_of_3_and_headline(tmp_path):
    runs = [_run(tmp_path / f"s{i}", [(1, {}), (31 + i, {"map": 37}), (58 + 2 * i, {"map": 0}), (97 + i, {"map": 0, "party": 1})]) for i in range(3)]
    got = ladder.score(runs)
    pallet = got["rungs"][1]
    assert pallet["steps"] == [58, 60, 62] and pallet["k"] == 3 and pallet["median"] == 60
    assert got["rungs"][0]["median"] == 32 and got["rungs"][3]["median"] == 98
    assert got["rungs"][4]["k"] == 0 and got["rungs"][4]["median"] is None
    assert got["highest"] == [4, 4, 4] and got["headline"] == 4 and "Pallet" in ladder.table(got)


def test_a_run_that_never_leaves_the_house_has_no_rung(tmp_path):
    got = ladder.score([_run(tmp_path / "a", [(1, {}), (2, {})])])
    assert got["highest"] == [0] and got["headline"] == 0 and all(r["k"] == 0 for r in got["rungs"])


def test_rungs_are_taken_by_first_decision_not_list_order(tmp_path):
    got = ladder.score([_run(tmp_path / "a", [(1, {"map": 12}), (5, {"map": 1})])])  # Route 1 and the city, never the Mart
    steps = {r["rung"]: r["steps"][0] for r in got["rungs"]}
    assert steps["Route 1"] == 1 and steps["Viridian City"] == 5 and steps["Viridian Mart"] is None
    assert got["highest"] == [6]


def test_title_screen_zero_ram_is_not_pallet(tmp_path):
    got = ladder.score([_run(tmp_path / "a", [(1, {"map": 0, "map_h": 0}), (9, {"map": 0, "map_h": 9})])])
    assert got["rungs"][1]["steps"] == [9]
