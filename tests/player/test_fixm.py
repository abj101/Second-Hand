"""Fix packet X: the card shows the story."""

from player import card, run
from player.act import clean
from player.journal import Journal
from player.records import Records
from player.review import Reviewer
from tests.agent.fakes import StubModel
from tests.player.screens import sensed
from tests.player.test_records import world
from tests.player.test_review import feed, lead as newlead, reply, state
from tests.player.test_card import lead


def test_a_text_is_stored_without_its_box_frame():
    assert clean("???\n? ?MOM: Right. ? ? ?\n ??? \n?All boys leave ?") == "MOM: Right.\nAll boys leave"


def test_the_reviewers_goal_is_kept_until_a_newer_one_and_shown_on_the_card(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path); s.goal = "Make progress in the game."
    s.step += 1; s.texts += ["Go and see PROF.OAK next door."]; rv.step(StubModel([reply(new=[], goal="See Prof. Oak next door.")]), s)
    s.step += 1; s.texts += ["Hello."]; rv.step(StubModel([reply(new=[], goal="")]), s)
    assert "Goal: See Prof. Oak next door." in card.card(s, card.options(s)) and Reviewer(tmp_path, "r").goal == "See Prof. Oak next door."


def test_a_goal_from_the_game_says_where_it_was_read_and_that_the_player_has_since_left_that_area(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path); read = s.map.area
    s.texts += ["It's time to go!"]; rv.step(StubModel([reply(new=[], goal="Go (leave) now.")]), s)
    s.step += 13
    assert rv.goal_line(s) == f"Go (leave) now. (read 13 decisions ago in {read})"
    s.map.area = "elsewhere"
    assert rv.goal_line(s) == f"Go (leave) now. (read 13 decisions ago in {read}; you have left {read} since: it may be done)"
    assert Reviewer(tmp_path, "r").goal_at == (s.step - 13, read)


def test_only_open_instruction_or_information_leads_with_a_named_target_are_shown_and_the_rest_stay_in_the_file(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path); rv.records = Records(tmp_path / "memory", s.looks)
    rv.records.name(rv.records.new("person", 0), "PROF.OAK", "said")
    feed(rv, s, ["PROF.OAK, next door, is looking for you", "You are strong.", "Hello there friend!"], newlead("PROF.OAK, next door, is looking for you", "PROF.OAK", "information"),
         newlead("You are strong.", "", "information"), newlead("Hello there friend!", "", "flavour"))
    assert [l["id"] for l in s.objectives] == ["L1"] and len(rv.leads) == 3
    assert 'PROF.OAK: "next door, is looking for you" (not seen yet)' in card.card(s, card.options(s))


def test_the_card_drops_journal_then_near_then_what_you_know_and_keeps_leads_to_the_end(tmp_path, monkeypatch):
    monkeypatch.setattr(card, "CARD_CAP", 1700)  # sized for a card without the map
    s = sensed(tmp_path); s.objectives = [lead("L1"), lead("L2")]
    s.records = Records(tmp_path / "memory", s.looks)
    for i in range(6): s.journal.close(s.journal.open(i, "explore north: " + "x" * 120, "n"), wake="finished", effects=["view_scrolled"], outcome="o")
    opts = [card.Option(n, "guess", "z" * 130, None, "guess") for n in range(1, 9)]
    text = card.card(s, opts)
    assert text.count("#") == 3 and text.count('PROF. OAK: "') == 2 and len(text) <= card.CARD_CAP  # journal went to KEEP; both leads stay


def test_ground_alone_does_not_end_dry_and_the_journal_and_tally_say_explored_only(tmp_path):
    j = Journal(tmp_path / "j.jsonl"); e = j.open(1, "go to X", ""); j.close(e, wake="arrived", effects=[], outcome="", key="k", new=[], cells=80)
    assert j.dry() == 1 and j.lines()[0].endswith("Got: nothing new (explored 80 cells).")
    s = sensed(tmp_path); s.journal = j
    o = card.Option(1, "place", "go to X", None, "measured"); j.entries[0]["key"] = card.okey(o.kind, o.target, s)
    assert card.tried(s, o, j.picks(cells=True)).endswith("explored only)")
    j.credit(e, ["area a2"]); assert j.dry() == 0 and card.tried(s, o, j.picks(cells=True)).endswith("gave something new last time)")


def test_new_cells_and_sight_born_records_are_not_story_but_a_name_given_to_a_record_is(tmp_path):
    s, rec = world(tmp_path); rv = Reviewer(tmp_path, "r"); rv.records = rec
    a = run._snap(s, rv); rec.see(s); b = run._snap(s, rv)
    assert run._new(a, b, s, set()) == []
    rec.name(next(r for r in rec.recs.values() if r.kind == "person"), "OAK", "said")
    assert run._new(b, run._snap(s, rv), s, set()) == ["name given"]


def test_every_animation_frame_of_a_standing_sprite_is_one_person_record(tmp_path):
    s, rec = world(tmp_path, kind=None)
    p = rec._stand("a", "a1", (3, 3), "person", 1); p.spot = ["a1", 3, 3]; p.last = 1
    assert rec._stand("b", "a1", (4, 4), "person", 5) is p  # another frame, one cell away, 4 decisions later
    assert rec._stand("c", "a1", (9, 9), "person", 6) is not p and rec._stand("d", "a1", (3, 3), "person", 40) is not p  # too far; too long ago


def test_a_person_is_captioned_on_the_second_sighting_not_at_birth(tmp_path):
    s, rec = world(tmp_path); model = StubModel([reply(caption="an old man")] * 3); s.frame = s.frame or __import__("PIL.Image", fromlist=["new"]).new("RGB", (160, 144))
    rec.see(s, model); assert model.calls == 0
    s.step = 2; rec.see(s, model); assert model.calls == 1 and next(r for r in rec.recs.values() if r.kind == "person").caption


def test_a_name_makes_a_record_only_with_three_capital_letters_in_the_quote_and_oak_is_prof_oak(tmp_path):
    s, rec = world(tmp_path); oak = rec.new("person", 1); rec.name(oak, "PROF.OAK", "said")
    rec.learn(s, {"facts": [{"subject": "OAK", "relation": "lives next to", "object": "me", "quote": "OAK lives next to me", "subject_kind": "person"},
                            {"subject": "OAK", "relation": "knows", "object": "Don", "quote": "OAK knows Don"}]})
    assert rec.by_name("OAK") is oak and rec.by_name("me") is None and rec.by_name("Don") is None and len(rec.named("OAK")) == 1


def test_the_where_line_names_a_place_once_without_a_second_looks_like(tmp_path):
    s = sensed(tmp_path); s.map.areas[s.map.area].caption = "a small room"; s.records = Records(tmp_path / "memory", s.looks); s.records.see(s)
    assert card.card(s, []).count("a small room") == 1


def test_a_lead_with_a_named_target_shows_and_makes_a_name_only_record(tmp_path):
    s, rec = world(tmp_path); rv = Reviewer(tmp_path, "r"); rv.records = rec
    rv.leads.append({"id": "L1", "quote": "PROF.OAK is looking for you", "target": "PROF.OAK", "sort": "information", "status": "open", "step": 1, "used": 0, "idx": 0, "born": 1, "where": None, "said": ""})
    assert rv.live() == rv.leads  # no record named it, still shown
    rec.lead(rv.leads[0], 1); oak = rec.by_name("PROF.OAK")
    assert oak and oak.kind == "person" and rec.named("OAK") == [oak]
    rec.lead(rv.leads[0], 2); assert len(rec.recs) == len([r for r in rec.recs.values()])  # a second call makes no second record
    assert sum("PROF.OAK" in r.names for r in rec.recs.values()) == 1


def test_names_are_letters_spaces_and_dots_with_no_question_mark(tmp_path):
    from player.review import okname
    assert okname("PROF.OAK") and okname("OAK LAB") and not okname("AJSSS??") and not okname("MO") and not okname("R2D2") and not okname("A?BC")
    s, rec = world(tmp_path)
    rec.learn(s, {"facts": [{"subject": "AJSSS??", "relation": "plays", "object": "SNES", "quote": "AJSSS?? is playing the SNES!"}]})
    assert rec.by_name("AJSSS??") is None
