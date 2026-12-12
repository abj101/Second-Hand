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


