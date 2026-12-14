"""Evaluator-only Pokémon Red RAM and tile-map reader.

Charmap entries with no single-character form decode to a fixed string (pokered constants/charmap.asm):
PK (0xE1), MN (0xE2), 'd (0xBB), 'l (0xBC), 's (0xBD), 't (0xBE), 'v (0xBF), 'r (0xE4), 'm (0xE5).
"""
from __future__ import annotations
from types import SimpleNamespace

# pokered symbol file (ram-dmg.sym) and source: wWarpEntries 0xD3AF (count 0xD3AE), wNumSigns 0xD4B0 and
# wSignCoords 0xD4B1, wCurMapConnections 0xD370, wCurMapTileset 0xD367, wTilesetBank 0xD52B,
# wTilesetCollisionPtr 0xD530, facing byte of sprite 0 (wSpriteStateData1 0xC100 + 9) at 0xC109.
_MAP_ID, _CONNECTIONS = 0xD35E, 0xD370
_WARP_COUNT, _WARPS = 0xD3AE, 0xD3AF
_SIGN_COUNT, _SIGNS = 0xD4B0, 0xD4B1
_TILESET_BANK, _COLLISION_PTR = 0xD52B, 0xD530
_FACING_BYTE = 0xC109
# HP is 2 bytes big-endian: battle mon wBattleMonHP/MaxHP, party mon 1 wPartyMon1HP/MaxHP, enemy wEnemyMonHP/MaxHP; badges byte; money 3 BCD bytes
_HP = {"hp": (0xD015, 0xD16C), "max_hp": (0xD023, 0xD18D), "enemy_hp": (0xCFE6,), "enemy_max_hp": (0xCFF4,)}
_BADGES, _MONEY = 0xD356, 0xD347
_BAG = 0xD31D  # wNumBagItems, then (item id, count) pairs from wBagItems 0xD31E (20 slots); Oak's Parcel is item 0x46
_EXTRA = {a + i for addrs in _HP.values() for a in addrs for i in (0, 1)} | {_BADGES, *range(_MONEY, _MONEY + 3), *range(_BAG, _BAG + 42)}
_FACING = {0x00: "DOWN", 0x04: "UP", 0x08: "LEFT", 0x0C: "RIGHT"}
# (direction, wCurMapConnections bit, connection header address); the header's first byte is the map id
_NEIGHBOURS = (("north", 0x08, 0xD371), ("south", 0x04, 0xD37C), ("west", 0x02, 0xD387), ("east", 0x01, 0xD392))
# map ids are the `map_const` order in pokered constants/map_constants.asm
MAP_NAMES = {0: "Pallet Town", 1: "Viridian City", 12: "Route 1", 37: "Red's House 1F", 38: "Red's House 2F",
             39: "Blue's House", 40: "Oak's Lab", 41: "Viridian Pokecenter", 42: "Viridian Mart"}

_ADDR = {"map": 0xD35E, "y": 0xD361, "x": 0xD362, "party": 0xD163,
         "battle": 0xD057, "player_name": 0xD158, "rival_name": 0xD34A,
         "map_h": 0xD368, "map_w": 0xD369, "screen_text": 0xC3A0, "sprites": 0xC100}
_CHARS = {**dict(zip(range(0x80, 0x9A), "ABCDEFGHIJKLMNOPQRSTUVWXYZ")),
          **dict(zip(range(0xA0, 0xBA), "abcdefghijklmnopqrstuvwxyz")), 0x7F: " ",
          **dict(zip(range(0x9A, 0xA0), "():;[]")), **dict(zip(range(0xF6, 0x100), "0123456789")),
          0xBA: "é", 0xE0: "'", 0xE3: "-", 0xE6: "?", 0xE7: "!", 0xE8: ".", 0xF3: "/", 0xF4: ",",
          0xE1: "PK", 0xE2: "MN", 0xBB: "'d", 0xBC: "'l", 0xBD: "'s", 0xBE: "'t", 0xBF: "'v", 0xE4: "'r", 0xE5: "'m"}


def _text(env, start: int, size: int) -> str:
    out = []
    for i in range(size):
        value = env.ram(start + i)
        if value == 0x50:
            break
        out.append(_CHARS.get(value, "?"))
    return "".join(out).rstrip()


def read(env) -> dict:
    stamp = None
    if callable(getattr(env, "read_ram", None)):
        addresses = tuple(sorted(set(_ADDR.values()) | _EXTRA | set(range(0xC3A0, 0xC3A0 + 360)) |
                                 set(range(0xD158, 0xD158 + 11)) | set(range(0xD34A, 0xD34A + 11)) |
                                 {0xC100 + slot * 16 + offset for slot in range(16) for offset in (0, 2, 4, 6)}))
        snapshot = env.read_ram(addresses); stamp = snapshot.frame
        env = SimpleNamespace(ram=snapshot.values.__getitem__)
    ram = env.ram
    row = {key: ram(addr) for key, addr in _ADDR.items() if key not in ("screen_text", "sprites")}
    for key, addrs in _HP.items():
        at = addrs[0] if len(addrs) == 1 or row["battle"] else addrs[1]  # the battle mon's HP during a battle, else party mon 1's
        row[key] = ram(at) << 8 | ram(at + 1)
    row["badges"] = bin(ram(_BADGES)).count("1")
    row["bag"] = [ram(_BAG + 1 + 2 * i) for i in range(min(ram(_BAG), 20))]
    row["money"] = int("".join(f"{ram(_MONEY + i):02x}" for i in range(3)))
    tilemap = [ram(0xC3A0 + i) for i in range(20 * 18)]
    row["text_box"] = any(tile in range(0x79, 0x7F) for i, tile in enumerate(tilemap)
                          if 12 <= i // 20 < 18)
    row["player_name"] = _text(env, 0xD158, 11)
    row["rival_name"] = _text(env, 0xD34A, 11)
    row["screen_text"] = "\n".join("".join(_CHARS.get(tile, "?") for tile in tilemap[y * 20:(y + 1) * 20]).rstrip()
                                    for y in range(18)).strip()
    row["sprites"] = sprites(env)
    if stamp is not None:
        row.update(generation=stamp.generation, frame_seq=stamp.frame_seq, captured_monotonic=stamp.captured_monotonic)
    return row


def sprites(env) -> list[dict]:
    out = []
    for slot in range(16):
        base = 0xC100 + slot * 16
        picture, image = env.ram(base), env.ram(base + 2)
        y, x = env.ram(base + 4), env.ram(base + 6)
        if picture not in (0, 0xFF) and image != 0xFF and 0 <= y < 144 and 0 <= x < 160:
            out.append({"slot": slot, "picture": picture, "y": y, "x": x})
    return out


def world(env) -> dict:
    ram = env.ram
    tiles = _passable_tiles(env)
    # the screen tilemap is the only source of tile ids; a half-scrolled frame reads stale tiles
    grid = [[ram(0xC3A0 + (2 * row + 1) * 20 + 2 * col) in tiles for col in range(10)] for row in range(9)]
    mask = ram(_CONNECTIONS)
    connections = {name: ram(addr) if mask & bit else None for name, bit, addr in _NEIGHBOURS}
    warps = [{"x": ram(_WARPS + 4 * i + 1), "y": ram(_WARPS + 4 * i), "to_map": ram(_WARPS + 4 * i + 3)}
             for i in range(ram(_WARP_COUNT))]
    signs = [{"x": ram(_SIGNS + 2 * i + 1), "y": ram(_SIGNS + 2 * i)} for i in range(ram(_SIGN_COUNT))]
    map_id = ram(_MAP_ID)
    return {"facing": _FACING[ram(_FACING_BYTE)], "warps": warps, "signs": signs, "connections": connections,
            "passable": grid, "name": MAP_NAMES.get(map_id, f"map {map_id}")}


def _passable_tiles(env) -> set[int]:
    """Tile ids of the current tileset's collision list in ROM, read as pokered's CheckTilePassable does (0xFF ends it)."""
    ram = env.ram
    ptr = ram(_COLLISION_PTR) | ram(_COLLISION_PTR + 1) << 8
    # pointers below 0x4000 are in the fixed bank (the bedroom's list is there); others use the tileset bank
    bank = 0 if ptr < 0x4000 else ram(_TILESET_BANK)
    tiles = set()
    while (tile := env.pyboy.memory[bank, ptr]) != 0xFF:
        tiles.add(tile)
        ptr += 1
    return tiles
