"""Teacher: one model call per question. Each function returns plain values; the caller stores them as source "guess"."""
from PIL import Image, ImageDraw

from player.looks import KINDS

LAYOUTS = ("world", "dialogue", "menu", "battle", "other")


def _ask(model, role, system, user, images=(), schema=None):
    """The reply's data dict, or None when there is no reply or no dict."""
    data = getattr(model.ask(system, user, list(images), schema, role=role), "data", None)
    return data if isinstance(data, dict) else None


def label_looks(model, tiles):
    """Tile id -> kind. All tiles go in one numbered sheet (4x, rows of 8); the i-th kind answers the i-th tile."""
    ids = list(tiles)
    if not ids: return {}
    sheet = Image.new("RGB", (min(8, len(ids)) * 72, -(-len(ids) // 8) * 84), "white")
    draw = ImageDraw.Draw(sheet)
    for i, tid in enumerate(ids):
        x, y = (i % 8) * 72, (i // 8) * 84
        draw.text((x + 4, y), str(i + 1), fill="black")
        sheet.paste(tiles[tid].convert("RGB").resize((64, 64), Image.NEAREST), (x + 4, y + 12))
    system = ("These are tiles of a top-down Game Boy game, numbered. Name each tile's kind: floor (walkable ground), "
              "wall, door, stairs, grass, water, ledge (one-way drop), counter, sign, person, object, text, or other.")
    data = _ask(model, "label_looks", system, f"{len(ids)} tiles, numbered 1 to {len(ids)} left to right, top to bottom. One kind per number, in order.", [sheet],
                {"type": "object", "required": ["kinds"], "properties": {"kinds": {"type": "array", "items": {"enum": list(KINDS)}}}})
    kinds = data.get("kinds") if data else None
    if not isinstance(kinds, list): return {}
    return {tid: kind for tid, kind in zip(ids, kinds) if kind in KINDS}


def read_text(model, frame):
    """The text shown on the frame, copied exactly, lines joined by newlines; "" when there is none."""
    data = _ask(model, "read_text", "Copy the text shown on this Game Boy frame exactly. Join lines with newlines.", "Copy the text.", [frame],
                {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}})
    text = data.get("text") if data else None
    return text if isinstance(text, str) else ""


def label_layout(model, frame):
    """What kind of screen the frame shows; "other" when the answer is not one of LAYOUTS."""
    data = _ask(model, "label_layout", "Name the kind of screen this Game Boy frame shows.", "Which layout is shown?", [frame],
                {"type": "object", "required": ["layout"], "properties": {"layout": {"enum": list(LAYOUTS)}}})
    layout = data.get("layout") if data else None
    return layout if layout in LAYOUTS else "other"


def check(model, frame, card):
    """Does the player's picture of the situation (card) match the frame? {"agree": bool, "wrong": what does not match}."""
    data = _ask(model, "check", "Compare the player's picture of the situation with this Game Boy frame.", f"Situation the player decided from:\n{card}\n\nDoes it match the frame? If not, say what is wrong.", [frame],
                {"type": "object", "required": ["agree", "wrong"], "properties": {"agree": {"type": "boolean"}, "wrong": {"type": "string"}}})
    if not data or not isinstance(data.get("agree"), bool) or not isinstance(data.get("wrong", ""), str):
        return {"agree": True, "wrong": ""}
    return {"agree": data["agree"], "wrong": data.get("wrong", "")}
