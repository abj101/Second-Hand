import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import truth_pokered


class FakeEnv:
    """RAM is a dict keyed by address; ROM bytes are a dict keyed by (bank, address), as pyboy.memory is."""

    def __init__(self, ram=None, rom=None):
        self._ram = dict(ram or {})
        self.pyboy = SimpleNamespace(memory=dict(rom or {}))

    def ram(self, addr):
        return self._ram.get(addr, 0)


def _tileset(passable_tiles):
    """RAM pointer to a collision list in the fixed bank at 0x1749 (as Red's house 2F has it), and the list in ROM, ended by 0xFF."""
    ram = {0xD52B: 0x25, 0xD530: 0x49, 0xD531: 0x17}
    rom = {(0, 0x1749 + i): tile for i, tile in enumerate([*passable_tiles, 0xFF])}
    return ram, rom


def test_world_decodes_warps_signs_connections_and_facing():
    tileset_ram, tileset_rom = _tileset([])
    ram = {**tileset_ram,
           0xD35E: 38, 0xC109: 0x04,  # Red's house 2F, sprite 0 facing UP
           0xD3AE: 2,  # two warps, 4 bytes each: y, x, dest warp, dest map
           0xD3AF: 7, 0xD3B0: 3, 0xD3B1: 0, 0xD3B2: 0,
           0xD3B3: 0, 0xD3B4: 4, 0xD3B5: 1, 0xD3B6: 37,
           0xD4B0: 1, 0xD4B1: 2, 0xD4B2: 5,  # one sign, 2 bytes each: y, x
           0xD370: 0x08 | 0x04,  # wCurMapConnections: north and south only
           0xD371: 1, 0xD37C: 12, 0xD387: 0xFF}  # north map 1, south map 12, west unused
    got = truth_pokered.world(FakeEnv(ram, tileset_rom))
    assert got["facing"] == "UP"
    assert got["name"] == "Red's House 2F"
    assert got["warps"] == [{"x": 3, "y": 7, "to_map": 0}, {"x": 4, "y": 0, "to_map": 37}]
    assert got["signs"] == [{"x": 5, "y": 2}]
    assert got["connections"] == {"north": 1, "south": 12, "west": None, "east": None}


def test_passable_grid_uses_the_bottom_left_tile_of_each_block():
    def tile_at(row, col):
        return 0xC3A0 + row * 20 + col
    tileset_ram, tileset_rom = _tileset([0x10, 0x20])
    ram = {**tileset_ram, **{tile_at(r, c): 0x01 for r in range(18) for c in range(20)}}  # 0x01 is not passable
    ram.update({tile_at(9, 8): 0x20,                              # bottom-left of cell (4, 4): passable
                tile_at(8, 8): 0x01, tile_at(9, 9): 0x01,         # other 8x8 tiles of that cell: not passable
                tile_at(9, 10): 0x01, tile_at(8, 10): 0x20, tile_at(9, 11): 0x20})  # cell (4, 5): only top and right are passable
    grid = truth_pokered.world(FakeEnv(ram, tileset_rom))["passable"]
    assert len(grid) == 9 and all(len(row) == 10 for row in grid)
    assert grid[4][4] is True
    assert grid[4][5] is False
    assert sum(sum(row) for row in grid) == 1


def test_digits_and_punctuation_decode():
    text = [0xF6, 0xFF, 0xE8, 0xE6, 0xE7, 0xE0, 0xE3, 0xE1, 0xE2, 0xBB, 0x9C, 0xF4]
    env = FakeEnv({0xC000 + i: value for i, value in enumerate(text)})
    assert truth_pokered._text(env, 0xC000, len(text)) == "09.?!'-PKMN'd:,"


def test_bedroom_checkpoint_has_the_stairs_warp():
    from agent.env_pyboy import PyBoyEnv, find_rom
    try:
        rom = Path(find_rom())
    except FileNotFoundError:
        pytest.skip("ROM not present")
    state = Path(os.getenv("AVATAR_RUNS", "runs")) / "m1_r39_boot" / "checkpoint" / "000040" / "pyboy.state"
    if not rom.exists() or not state.exists():
        pytest.skip("ROM or checkpoint not present")
    env = PyBoyEnv(state=str(state))
    try:
        got = truth_pokered.world(env)
    finally:
        env.close()
    assert got["name"] == "Red's House 2F"
    assert any(warp["to_map"] == 37 for warp in got["warps"])  # the stairs down to Red's House 1F


def test_hp_badges_and_money_decode():
    ram = {0xD16C: 0x01, 0xD16D: 0x2C, 0xD18D: 0x01, 0xD18E: 0x90,  # party mon 1: 300 / 400
           0xD015: 0x00, 0xD016: 0x14, 0xD023: 0x00, 0xD024: 0x20,  # battle mon: 20 / 32
           0xCFE6: 0x00, 0xCFE7: 0x0A, 0xCFF4: 0x00, 0xCFF5: 0x0F,
           0xD356: 0b00000101, 0xD347: 0x12, 0xD348: 0x34, 0xD349: 0x56}
    got = truth_pokered.read(FakeEnv(ram))
    assert (got["hp"], got["max_hp"]) == (300, 400) and got["badges"] == 2 and got["money"] == 123456
    got = truth_pokered.read(FakeEnv({**ram, 0xD057: 1}))
    assert (got["hp"], got["max_hp"], got["enemy_hp"], got["enemy_max_hp"]) == (20, 32, 10, 15)
