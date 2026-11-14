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


def test_people_are_listed_by_name_or_caption_with_distance_direction_what_they_said_and_how_sure(tmp_path):
    s, rec, p = world(tmp_path)
    p.caption = "an old man in a white coat"
    assert know.people(s)[0].startswith("an old man in a white coat (") and "2 steps east" in know.people(s)[0] and "said" not in know.people(s)[0]
    rec.link(p.id, "said", "text:Hello there, I am OAK!", "said", 3); rec.name(p, "OAK", "said", step=s.step)
    assert know.people(s)[0] == 'OAK: 2 steps east, last said "Hello there, I am OAK!"'
    assert "Near you: OAK: 2 steps east" in card.card(s, card.options(s))


def test_a_guess_that_an_unnamed_person_is_a_named_one_becomes_a_talk_option_marked_unconfirmed(tmp_path):
    s, rec, p = world(tmp_path)
    oak = rec.new("person", 1); rec.name(oak, "OAK", "mention")
    rec.link(p.id, "same_as", oak.id, "guess")
    opts = card.options(s); o = next(o for o in opts if o.kind == "thing")
    assert "(probably OAK)" in o.text and "not checked yet" in o.text and o.source == "guess" and o.target.pos == (PLAYER[0] + 2 + s.map.pos[0] - PLAYER[0], s.map.pos[1])
    assert "maybe OAK" in know.people(s)[0]
    assert len(opts) >= len(card.options(sensed(tmp_path / "x")))  # a guess only adds
    rec.contradict(p.id, "same_as", oak.id); rec.contradict(p.id, "same_as", oak.id)  # text says otherwise: the majority flips and the offer goes
    assert "probably OAK" not in " ".join(o.text for o in card.options(s))


def test_a_person_nobody_has_named_is_offered_by_caption_never_by_bare_kind(tmp_path):
    s, rec, p = world(tmp_path); p.caption = "a girl in a red dress"
    o = next(o for o in card.options(s) if o.kind == "thing")
    assert "a girl in a red dress" in o.text and "the person" not in o.text and "2 steps east" in o.text


def test_what_you_know_resolves_each_lead_through_records_and_keeps_at_most_five_lines(tmp_path):
    s, rec, p = world(tmp_path); s.objectives = [lead()]
    assert know.known(s) == [] and know.lead_lines(s) == ['OAK: "Go and see OAK now" (not seen yet)']  # no record is named OAK: nothing to resolve
    oak = rec.new("person", 1); rec.name(oak, "OAK", "said")
    assert know.lead_lines(s) == ['OAK: "Go and see OAK now" (not seen yet)']
    oak.where["a1|3|0"] = 1; rec.of_area("a1").caption = "a small room"; rec.link(oak.id, "at", rec.of_area("a1").id, "seen", 2)
    lines = know.known(s)
    assert know.lead_lines(s) == ['OAK: "Go and see OAK now" (seen: here, 3 steps)'] and "OAK at" in lines[0]
    for i in range(8): rec.link(oak.id, f"knows{i}", rec.new("person", 1, caption=f"p{i}").id, "said", 3)
    assert len(know.known(s)) == know.LINES and "What you know:" in card.card(s, card.options(s))
    rec.contradict(oak.id, "at", rec.of_area("a1").id); rec.contradict(oak.id, "at", rec.of_area("a1").id)
    assert not any("OAK at" in l for l in know.known(s))  # a contradicted link drops out by majority


def test_a_lead_with_a_seen_target_in_another_area_is_a_destination_there_and_reaching_it_is_by_route(tmp_path):
    s, rec, p = world(tmp_path); mp = s.map; other = mp._mint()
    e = mp.edge(mp.area, (1, 0), "UP"); e.tally.update(cut=2); e.to_area, e.to_pos = other, (0, 0)
    oak = rec.new("person", 1); rec.name(oak, "OAK", "said"); oak.where[f"{other}|4|4"] = 1
    s.objectives = [lead()]
    dest, _ = know.resolve(s.objectives[0], s)
    assert dest.area == other and dest.pos == (4, 4) and dest.steps > 0
    first = card.options(s)[0]
    assert first.text.startswith("D1: go to OAK (lead L1;") and first.target.lead == "L1" and first.target.kind == "thing"


def test_untested_items_in_the_place_where_a_leads_target_stands_come_first(tmp_path, monkeypatch):
    s, rec, p = world(tmp_path); mp = s.map; other = mp._mint()
    e = mp.edge(mp.area, (1, 0), "UP"); e.tally.update(cut=2); e.to_area, e.to_pos = other, (0, 0)
    oak = rec.new("person", 1); rec.name(oak, "OAK", "said"); oak.where[f"{other}|9|9"] = 1; s.objectives = [lead()]
    mk = lambda n, kind, area: card.Option(n, kind, kind, card.Dest(kind, area, (n, n), "UP"), "measured")
    monkeypatch.setattr(card, "options", lambda s, wide=False: [mk(1, "thing", mp.area), mk(2, "talk", mp.area), mk(3, "thing", other), mk(4, "talk", other)])
    assert [t[2].area for t in card.untested(s)] == [other, other, mp.area, mp.area]
    s.objectives = []; assert [t[2].area for t in card.untested(s)] == [mp.area, mp.area, other, other]  # no open lead: the options' own order


def test_the_old_word_counting_and_where_read_options_are_gone(tmp_path):
    from player import review
    assert not hasattr(review, "match") and not hasattr(review, "counting") and not hasattr(card, "_where_read")
    s = sensed(tmp_path); other = s.map._mint(); e = s.map.edge(s.map.area, (1, 0), "UP"); e.tally.update(cut=2); e.to_area, e.to_pos = other, (0, 0)
    s.texts, s.text_places = ["OAK LAB sign"], [("OAK LAB sign", other, (3, 4), "UP")]
    s.objectives = [lead(target="OAK LAB")]  # the text names the lab, but no record does: no word-matched destination
    assert not any("where you read" in o.text or getattr(o.target, "lead", "") for o in card.options(s))
