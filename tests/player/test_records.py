
import numpy as np

from player import run
from player.map import Edge
from player.records import Records
from player.senses import COLS, ROWS
from tests.agent.fakes import StubModel
from tests.player.screens import FLOOR, sensed, set_kind, view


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


