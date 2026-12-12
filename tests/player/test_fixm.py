"""Fix packet X: the card shows the story."""

from player import card, run
from player.act import clean
from player.journal import Journal
from player.records import Records
from tests.agent.fakes import StubModel
from tests.player.screens import sensed
from tests.player.test_records import world
from tests.player.test_card import lead


def test_a_text_is_stored_without_its_box_frame():
    assert clean("???\n? ?MOM: Right. ? ? ?\n ??? \n?All boys leave ?") == "MOM: Right.\nAll boys leave"


def test_every_animation_frame_of_a_standing_sprite_is_one_person_record(tmp_path):
    s, rec = world(tmp_path, kind=None)
    p = rec._stand("a", "a1", (3, 3), "person", 1); p.spot = ["a1", 3, 3]; p.last = 1
    assert rec._stand("b", "a1", (4, 4), "person", 5) is p  # another frame, one cell away, 4 decisions later
    assert rec._stand("c", "a1", (9, 9), "person", 6) is not p and rec._stand("d", "a1", (3, 3), "person", 40) is not p  # too far; too long ago


