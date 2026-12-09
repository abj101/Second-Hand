"""The eyes set's two cell conversions on made-up numbers (no ROM, model or network)."""
from scripts.eyes_set import sprite_cell, warp_cell


def test_warp_cell_puts_the_player_warp_on_the_player_cell_and_offsets_the_rest():
    assert warp_cell(12, 5, 12, 5) == (4, 4)  # the warp under the player
    assert warp_cell(13, 5, 12, 5) == (5, 4)  # one map cell to the right is one screen cell right
    assert warp_cell(12, 3, 12, 5) == (4, 2)  # two map cells up is two screen cells up
    assert warp_cell(9, 9, 12, 5) == (1, 8)  # down and left


def test_sprite_cell_divides_the_pixel_by_16_and_lifts_the_sprite_by_4_pixels():
    assert sprite_cell(64, 64) == (4, 4)  # the player sprite's usual top-left pixel
    assert sprite_cell(64, 60) == (4, 4)  # drawn 4 px above
    assert sprite_cell(64, 48) == (4, 3)  # a whole cell above
    assert sprite_cell(79, 79) == (4, 5)  # bottom of cell 4 lifts into row 5
    assert sprite_cell(0, 0) == (0, 0)
