
import numpy as np

from player import review, run
from player.map import Edge
from player.records import Records
from player.review import propose
from player.senses import COLS, ROWS
from tests.agent.fakes import StubModel
from tests.player.screens import FLOOR, sensed, set_kind, view
from tests.player.test_review import reply


def world(tmp_path, at=(6, 4), look="P", kind="person"):
    """A state whose screen holds one labelled sprite cell at screen (col, row) `at`."""
    cells = [[FLOOR] * COLS for _ in range(ROWS)]; cells[at[1]][at[0]] = look
    s = sensed(tmp_path, view(cells=cells))
    if kind: set_kind(s.looks, look, kind, "game", step=0)
    return s, Records(tmp_path / "memory", s.looks)


def test_a_labelled_cell_on_screen_is_a_person_record_seen_at_the_place_and_counted_each_time(tmp_path):
    s, rec = world(tmp_path); rec.see(s); s.step = 2; rec.see(s)
    (p,) = [r for r in rec.recs.values() if r.kind == "person"]
    assert p.looks == ["P"] and sum(p.where.values()) == 2 and rec.links[(p.id, "at", rec.of_area("a1").id)]["n"] == 2


def test_a_cell_whose_look_differs_from_its_stable_majority_is_something_standing_there(tmp_path):
    s, rec = world(tmp_path, look=FLOOR, kind=None)  # an all-floor screen: the look table knows nothing of P
    for step in (2, 3): s.map.see(view(), step)  # three views make the floor each cell's stable look
    s.view = view(cells=[["P" if (c, r) == (6, 4) else FLOOR for c in range(COLS)] for r in range(ROWS)])
    s.map.see(s.view, 4); s.step = 4
    rec.see(s)
    assert [r.looks for r in rec.recs.values() if r.kind == "person"] == [["P"]]


def test_an_interior_holds_its_door_edge_and_is_linked_inside_the_outer_place(tmp_path):
    s, rec = world(tmp_path); mp = s.map; mp._mint()
    mp.edges[("a1", (1, 1), "UP")] = Edge("a1", (1, 1), "UP", 3, to_area="a2", to_pos=(0, 0))
    rec.see(s); inner = rec.of_area("a2")
    assert inner.door == ["a1", 1, 1, "UP"] and rec.links[(inner.id, "inside", rec.of_area("a1").id)]["source"] == "seen"


def test_recognition_is_graded_partial_matches_count_and_the_word_follows_the_gap(tmp_path):
    s, rec = world(tmp_path)
    a = np.zeros((16, 16), dtype=np.uint8); b = a.copy(); b.flat[:25] = 9  # B differs from A in about 10% of its pixels
    s.looks._crops = {"A": a, "B": b, "C": a + 7}
    one = rec.new("person", 1, looks=["A"])
    assert rec.recognise("A")[0][1] == 1.0 and 0.85 < rec.recognise("B")[0][1] < 0.95 and rec.recognise("C") == []
    assert rec.verdict(rec.recognise("A"))[0] == "probably" and rec.verdict(rec.recognise("C"))[0] == "unknown"
    one.where = {"a1|0|0": 3}; assert rec.verdict(rec.recognise("A", "a1", (0, 0)))[0] == "sure"
    two = rec.new("person", 1, looks=["B"]); word, near = rec.verdict(rec.recognise("B", "a9"))
    assert word == "maybe" and {r.id for r in near} == {one.id, two.id}


def test_text_names_the_speaker_and_confirms_a_guess_and_counts_against_the_other_guess(tmp_path):
    s, rec = world(tmp_path); rec.see(s)
    (npc,) = [r for r in rec.recs.values() if r.kind == "person"]
    oak, gary = rec.new("person", 1), rec.new("person", 1); rec.name(oak, "OAK", "mention"); rec.name(gary, "GARY", "mention")
    rec.link(npc.id, "same_as", oak.id, "guess"); rec.link(npc.id, "same_as", gary.id, "guess")
    left = (1, 0); s.text_places.append(("There you are!", "a1", left, "RIGHT"))  # read standing left of the sprite, facing it
    rec.hear(s); s.step = 5
    assert rec.speaker == npc.id and rec.links[(npc.id, "said", "text:There you are!")]["source"] == "said"
    rec.learn(s, {"speaker": "OAK", "facts": [], "guesses": []})
    assert npc.names == {"OAK": {"said": 1}} and rec.links[(npc.id, "same_as", oak.id)]["source"] == "said"
    wrong = rec.links[(npc.id, "same_as", gary.id)]
    assert wrong["against"] == 1 and wrong["source"] == "guess" and not rec.believed(wrong)


def test_a_record_that_keeps_being_called_something_else_splits_and_nothing_is_deleted(tmp_path):
    rec = Records(tmp_path); r = rec.new("person", 1, looks=["P"]); rec.name(r, "OAK", "said")
    for i in range(2): assert rec.name(r, "GARY", "said", i) is r
    new = rec.name(r, "GARY", "said", 9)
    assert new is not r and "GARY" in new.names and r.name() == "OAK" and "GARY" not in r.names and r.against == {"GARY": 3} and new.looks == ["P"] and len(rec.recs) == 2


def test_a_guess_only_adds_and_a_sighting_or_text_confirms_it(tmp_path):
    rec = Records(tmp_path)
    rec.link("R1", "at", "R2", "seen"); rec.link("R1", "at", "R2", "guess")
    assert rec.links[("R1", "at", "R2")]["source"] == "seen" and rec.links[("R1", "at", "R2")]["n"] == 1
    rec.link("R3", "same_as", "R4", "guess"); rec.link("R3", "same_as", "R4", "said")
    assert rec.links[("R3", "same_as", "R4")]["source"] == "said"


def test_facts_are_kept_only_when_the_quote_is_in_the_text_and_hold_both_names(tmp_path):
    texts = ["OAK: I am the neighbour of DAISY.", "Hi"]
    extra = {}
    model = StubModel([reply(new=[], speaker="OAK", facts=[
        {"subject": "OAK", "relation": "neighbour of", "object": "DAISY", "quote": "I am the neighbour of DAISY."},
        {"subject": "OAK", "relation": "owns", "object": "RED", "quote": "OAK owns the house of RED"},
        {"subject": "OAK", "relation": "likes", "object": "TEA", "quote": "I am the neighbour of DAISY."}], guesses=[{"record": "R1", "probably": "OAK"}])])
    propose(model, texts, texts, [], [], None, ["R1 person: old man"], extra)
    assert [f["object"] for f in extra["facts"]] == ["DAISY"] and extra["speaker"] == "OAK" and extra["guesses"] == [{"record": "R1", "probably": "OAK"}]
    s, rec = world(tmp_path); rec.name(rec.new("person", 1), "OAK", "said"); rec.learn(s, extra)
    assert rec.by_name("DAISY").kind == "object" and any(l["relation"] == "neighbour of" and l["source"] == "said" for l in rec.links.values())


def test_a_guess_from_the_reviewer_links_an_unnamed_record_to_a_named_one_as_a_guess_only(tmp_path):
    s, rec = world(tmp_path); a = rec.new("person", 1); oak = rec.new("person", 1); rec.name(oak, "OAK", "mention")
    rec.learn(s, {"guesses": [{"record": a.id, "probably": "OAK"}, {"record": "R99", "probably": "OAK"}]})
    assert [l["source"] for l in rec.links.values()] == ["guess"] and rec.unnamed() == [f"{a.id} person: no caption"]


def test_a_lead_links_to_the_records_its_target_names(tmp_path):
    rec = Records(tmp_path); oak = rec.new("person", 1); rec.name(oak, "PROF. OAK", "said")
    rec.lead({"id": "L1", "target": "PROF. OAK"}, 4); rec.lead({"id": "L2", "target": "GARY"}, 4)
    gary = rec.by_name("GARY")  # a target no record has yet is born as a name-only record
    assert list(rec.links) == [("L1", "targets", oak.id), ("L2", "targets", gary.id)]


def test_a_place_is_ranked_by_the_share_of_cells_that_agree_and_without_overlap_by_its_set_of_looks(tmp_path):
    s, rec = world(tmp_path); rec.see(s)
    word, got, via = rec.place(s.view, s.map)
    assert (word, via, got[0][0].area) == ("probably", "overlap", "a1") and got[0][1] == 1.0
    other = view(cells=[["x"] * COLS for _ in range(ROWS)]); other.cells[0][0] = FLOOR
    s.map.areas["a1"].cells = {(100 + i, 100): FLOOR for i in range(3)} | {(100, 101): "x"}  # nothing at the positions the screen covers
    word, got, via = rec.place(other, s.map)
    assert (word, via) == ("maybe", "kind") and got[0][0].area == "a1"


def test_records_and_links_survive_a_reload(tmp_path):
    s, rec = world(tmp_path); rec.see(s); rec.save()
    again = Records(tmp_path / "memory", s.looks)
    assert again.recs.keys() == rec.recs.keys() and again.links == rec.links and again.of_area("a1").id == rec.of_area("a1").id


def test_a_name_given_counts_as_story_but_a_record_born_from_sight_does_not(tmp_path):
    s, rec = world(tmp_path); rv = review.Reviewer(tmp_path, "r"); rv.records = rec
    a = run._snap(s, rv); rec.see(s); b = run._snap(s, rv)
    assert run._new(a, b, s, set()) == []  # a record born from sight is ground, not story
    rec.name(next(iter(rec.recs.values())), "OAK", "said"); c = run._snap(s, rv)
    assert run._new(b, c, s, set()) == ["name given"] and run._new(c, run._snap(s, rv), s, set()) == []
