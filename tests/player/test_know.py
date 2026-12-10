"""M2: the card and the planner read the linked memory."""
from player import card, know
from player.records import Records
from player.senses import COLS, PLAYER, ROWS
from tests.player.screens import FLOOR, sensed, set_kind, view


def world(tmp_path, look="P"):
    """A state whose screen holds one labelled person two cells right of the player, with a Records store attached."""
    cells = [[FLOOR] * COLS for _ in range(ROWS)]; cells[PLAYER[1]][PLAYER[0] + 2] = look
    s = sensed(tmp_path, view(cells=cells)); set_kind(s.looks, look, "person", "game", step=0)
    s.records = Records(tmp_path / "memory", s.looks); s.records.see(s)
    (p,) = [r for r in s.records.recs.values() if r.kind == "person"]
    return s, s.records, p


def lead(i="L1", target="OAK", **kw): return {"id": i, "quote": "Go and see OAK now", "target": target, "sort": "instruction", "status": "open", "where": None, **kw}


def test_the_where_line_names_the_place_with_how_sure_and_never_shows_coordinates(tmp_path):
    s, rec, _ = world(tmp_path); here = rec.of_area("a1")
    assert "position" not in card.card(s, card.options(s))
    rec.name(here, "PALLET HOUSE", "sign", step=1)  # a name just confirmed: sure, said by name
    assert know.where(s) == "PALLET HOUSE" and card.card(s, []).splitlines()[:2] == ["You are the player.", "Where: PALLET HOUSE."]
    here.confirmed = -10 ** 6; here.names.clear(); here.caption = "a small room"
    assert know.where(s) == 'probably the place that looks like "a small room"'  # nothing confirmed it: a guess, by caption
    b = rec.new("place", 1, area="a9", caption="a small hall"); s.map._mint()  # a second place looks as much like the screen
    s.map.areas["a2"].cells = dict(s.map.areas["a1"].cells); rec.place_of["a2"] = b.id; b.area = "a2"
    assert know.where(s).startswith("maybe ") and " or " in know.where(s)


def test_the_old_word_counting_and_where_read_options_are_gone(tmp_path):
    from player import review
    assert not hasattr(review, "match") and not hasattr(review, "counting") and not hasattr(card, "_where_read")
    s = sensed(tmp_path); other = s.map._mint(); e = s.map.edge(s.map.area, (1, 0), "UP"); e.tally.update(cut=2); e.to_area, e.to_pos = other, (0, 0)
    s.texts, s.text_places = ["OAK LAB sign"], [("OAK LAB sign", other, (3, 4), "UP")]
    s.objectives = [lead(target="OAK LAB")]  # the text names the lab, but no record does: no word-matched destination
    assert not any("where you read" in o.text or getattr(o.target, "lead", "") for o in card.options(s))
