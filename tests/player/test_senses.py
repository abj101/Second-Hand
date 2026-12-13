"""classify() maps a pair of frames around one press to moved / blocked / cut / event."""
import hashlib
import random

import numpy as np
from PIL import Image

from bench.executor import BLOCKED, CUT, MOVED, classify


def _scrolled_pair(seed=0, h=64, w=64, tile=16):
    """Noise frame, and the same content shifted up by one tile (camera follows a walk DOWN)."""
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 256, size=(h + tile, w, 3), dtype=np.uint8)
    before = base[:h]
    after = base[tile:tile + h]
    return Image.fromarray(before, "RGB"), Image.fromarray(after, "RGB")


def test_classify_keeps_emulator_step_behaviour():
    before, after = _scrolled_pair()
    assert classify(before, after, "DOWN", False) == MOVED
    assert classify(before, before.copy(), "DOWN", False) == BLOCKED
    assert classify(before, after, "DOWN", True) == CUT


from types import SimpleNamespace

from PIL import ImageDraw

from player import senses
from player.senses import CELL, COLS, GLYPH, ROWS, cells, glyphs, look
from tests.player.fakes import window

def _frame(seed=0):
    rng = random.Random(seed)
    img = Image.new("RGB", (160, 144))
    img.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(160 * 144)])
    return img


def test_look_hash_matches_the_agent_store_expression():
    tile = _frame(1).crop((0, 0, CELL, CELL))
    expected = hashlib.blake2b(tile.convert("L").tobytes(), digest_size=8).hexdigest()
    assert look(tile) == expected
    assert len(look(tile)) == 16
    # store-row cross-check skipped: looks rows carry no frame bytes, so a stored hash cannot be recomputed without the run's frames.


def test_cells_and_glyphs_have_screen_shape_and_stable_hashes():
    frame = _frame(2)
    grid = cells(frame)
    assert (len(grid), len(grid[0])) == (ROWS, COLS) == (9, 10)
    fine = glyphs(frame)
    assert (len(fine), len(fine[0])) == (18, 20)
    assert cells(frame.copy()) == grid
    assert glyphs(frame.copy()) == fine

    changed = frame.copy()
    x, y = 3 * CELL + 5, 2 * CELL + 5  # inside cell (col 3, row 2)
    changed.putpixel((x, y), tuple(255 - c for c in frame.getpixel((x, y))))
    new_grid = cells(changed)
    assert [(r, c) for r in range(ROWS) for c in range(COLS) if new_grid[r][c] != grid[r][c]] == [(2, 3)]
    new_fine = glyphs(changed)
    differing = [(r, c) for r in range(18) for c in range(20) if new_fine[r][c] != fine[r][c]]
    assert differing == [(y // GLYPH, x // GLYPH)]


def test_senses_position_follows_scrolls_and_resets_on_a_blank_cut():
    s = senses.Senses()
    s.listen(window(), 1); s.listen(window(16, 0), 2)  # camera moves right: the picture scrolls left by one tile
    view = s.view(window(16, 0))
    assert (view.pos, view.area_cut) == ((1, 0), False)
    s.listen(window(16, 16), 3)
    assert s.view(window(16, 16)).pos == (1, 1)
    s.listen(Image.new("RGB", (160, 144), "white"), 4); s.listen(window(), 5)
    view = s.view(window())
    assert (view.pos, view.area_cut) == ((0, 0), True)


def _box(text):
    frame = Image.new("RGB", (160, 144), "white"); draw = ImageDraw.Draw(frame)
    draw.rectangle((3, 99, 156, 140), outline="black"); draw.text((16, 112), text, fill="black")
    return frame


def test_layout_ignores_text_inside_a_box_and_world_frames_have_no_box():
    assert senses.layout(_box("HELLO")) == senses.layout(_box("A DIFFERENT LINE")) != "open"
    assert senses.layout(window()) == "open"


def _ruled(texture):
    frame = Image.new("RGB", (160, 144), "white"); draw = ImageDraw.Draw(frame)
    draw.rectangle((3, 99, 156, 140), outline="black")
    if texture: frame.paste(_frame(3).crop((4, 100, 156, 140)), (4, 100))  # noise inside: no paper
    return frame


def test_a_ruled_frame_with_texture_inside_is_open_and_the_same_frame_with_blank_paper_is_a_box():
    assert senses.layout(_ruled(texture=True)) == "open"
    assert senses.layout(_ruled(texture=False)) != "open"


def test_real_frames_mart_roof_is_open_and_a_dialogue_box_is_not():
    from pathlib import Path
    import pytest
    frames = Path(__file__).resolve().parents[2] / "runs" / "long_1" / "frames"
    if not (frames / "000087.png").exists() or not (frames / "000046.png").exists(): pytest.skip("No local run frames (runs/long_1)")
    assert senses.layout(Image.open(frames / "000087.png").convert("RGB")) == "open"  # Viridian Mart roof
    assert senses.layout(Image.open(frames / "000046.png").convert("RGB")) != "open"


def _press(key, before, after, frames, ram_a, ram_b, **kw):
    from player.corpus import Press
    return Press("r", 1, key, before, after, frames, False, (0, 0), ram_a, ram_b, **kw)


RAM = lambda m, x, y: {"map": m, "x": x, "y": y, "text_box": False, "battle": 0}
CORPUS = lambda *presses: SimpleNamespace(presses=lambda run: iter(presses), divergence=lambda run: {"windows": 1, "dropped": 0, "steps_kept": 2})


def test_score_counts_map_joins_apart_from_position_agreement():
    walk = _press("DOWN", window(), window(0, 16), [window(0, 8), window(0, 16)], RAM(1, 5, 5), RAM(1, 5, 6))
    join = _press("UP", window(0, 16), window(), [window()], RAM(1, 5, 5), RAM(2, 5, 4))
    result = senses.score_run("r", CORPUS(walk, join))
    assert {k: result["rows"]["all"][k] for k in ("position_n", "position_ok", "outcome_n")} == {"position_n": 1, "position_ok": 1, "outcome_n": 2}
    assert result["map_joins"] == 1 and result["confusion"] == {"moved>moved": 2}


def test_score_position_starts_afresh_at_every_press_so_a_checkpoint_load_cannot_carry_a_wrong_position():
    walk = lambda **kw: _press("DOWN", window(), window(0, 16), [window(0, 16)], RAM(1, 5, 5), RAM(1, 5, 6), **kw)
    result = senses.score_run("r", CORPUS(walk(window="diverged"), walk(window="diverged", resync=True), walk()))
    rows = result["rows"]
    assert (rows["all"]["position_ok"], rows["all"]["position_n"], rows["diverged"]["position_n"], rows["faithful"]["position_n"]) == (3, 3, 2, 1)


def test_a_blank_cut_says_whether_the_world_was_walked_into_it_even_across_a_fade_jump():
    import random
    noise = Image.frombytes("RGB", (160, 144), random.Random(1).randbytes(160 * 144 * 3))  # a half-faded frame: no scroll fits it
    s = senses.Senses()
    s.listen(window(), 1); s.listen(window(16, 0), 2); s.listen(noise, 3); s.listen(Image.new("RGB", (160, 144), "white"), 4); s.listen(window(), 5)
    view = s.view(window())
    assert (view.area_cut, view.walked) == (True, True)
    t = senses.Senses()
    t.listen(window(), 1); t.listen(Image.new("RGB", (160, 144), "white"), 2); t.listen(window(), 3)
    view = t.view(window())
    assert (view.area_cut, view.walked) == (True, False)  # a menu pick straight into a picture: nothing scrolled


def test_moving_water_does_not_hide_a_step_or_a_bump():
    rng = np.random.default_rng(0); land = rng.integers(0, 4, (12 * 16, 14 * 16), dtype=np.uint8) * 85; land[40:, 100:] = 0
    def shot(x, phase):
        pic = land[16:160, x:x + 160].copy(); water = np.indices(pic.shape)[1] + x < 90; pic[water] = (rng.integers(0, 4, pic.shape, dtype=np.uint8) * 85)[water]  # water: another picture every time
        return Image.fromarray(pic).convert("RGB")
    assert senses.outcome(shot(16, 0), shot(32, 1), "RIGHT", False) == "moved"
    assert senses.outcome(shot(16, 0), shot(16, 1), "RIGHT", False) == "blocked"
