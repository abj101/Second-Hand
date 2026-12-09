"""The two rules the own-outcome labels rest on, on made-up inputs. No ROM, model or network."""
from bench.executor import BLOCKED, CUT, EVENT, MOVED
from player.senses import PLAYER
from scripts.eyes2_labels import front, label


def test_press_outcome_becomes_walkable_and_door():
    assert label(MOVED) == (True, False)  # the view scrolled one cell: walkable, no door
    assert label(BLOCKED) == (False, False)  # nothing moved: not walkable
    assert label(CUT) == (True, True)  # black screen: walkable, and a door
    assert label(EVENT) is None  # a text box or battle teaches nothing
    assert label("moved") == (True, False)


def test_labelled_cell_is_the_cell_in_front_of_the_player():
    assert PLAYER == (4, 4)  # the player is always on the same screen cell
    assert front("UP") == (4, 3)
    assert front("DOWN") == (4, 5)
    assert front("LEFT") == (3, 4)
    assert front("RIGHT") == (5, 4)
