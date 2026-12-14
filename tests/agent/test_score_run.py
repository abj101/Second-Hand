from scripts.score_run import score


def test_score_skips_fresh_boot_intro_and_finds_milestones():
    def row(step, map, party=0, battle=0, x=0, y=0):
        return {"step": step, "map": map, "x": x, "y": y, "party": party, "battle": battle}
    rows = [
        row(1, 0),                       # misleading map 0 in the title screen
        row(2, 38, x=3, y=6),
        row(3, 37, x=7, y=1),            # house
        row(4, 40),                      # lab
        row(5, 40, party=1),             # starter
        row(6, 40, party=1, battle=2),
        row(7, 40, party=1, battle=2),
        row(8, 40, party=1),             # battle end
        row(9, 12, party=1, x=5, y=30),  # Route 1
        row(10, 12, party=1, x=5, y=11),
    ]
    assert score(rows) == {
        "house": 3, "town": "-", "lab": 4, "starter": 5, "battle": 6, "battle_end": 8,
        "route1": 9, "route1_min_y": 11, "M2": 10, "mart": "-", "parcel": "-", "M3": "-",
        "decisions": 10, "in_battle": 2, "last": "12 (5,11)",
    }


def test_score_finds_the_parcel_and_its_delivery():
    def row(step, map, bag=()):
        return {"step": step, "map": map, "x": 0, "y": 0, "party": 1, "battle": 0, "bag": list(bag)}
    rows = [row(1, 1), row(2, 42), row(3, 42, [0x46]), row(4, 0, [0x46]), row(5, 40, [0x46]), row(6, 40)]
    got = score(rows)
    assert (got["mart"], got["parcel"], got["M3"]) == (2, 3, 6)
