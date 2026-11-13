"""Teacher: one model call per question. Each function returns plain values; the caller stores them as source "guess"."""
from PIL import Image, ImageDraw

from player.looks import KINDS

LAYOUTS = ("world", "dialogue", "menu", "battle", "other")
OWNERS, LABELS, READ_TOKENS = ("you", "enemy", "none"), ("health", "level", "money", "move", "item", "name", "other"), 200  # READ_TOKENS: output cap of read_text


def _ask(model, role, system, user, images=(), schema=None, **options):
    """The reply's data dict, or None when there is no reply or no dict."""
    data = getattr(model.ask(system, user, list(images), schema, role=role, **options), "data", None)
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
                {"type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}, max_tokens=READ_TOKENS)
    text = data.get("text") if data else None
    return text if isinstance(text, str) else ""


def fill_blank(model, line, blanks):
    """One text line with each unknown glyph shown as `_` (no image): the 1 or 2 characters under each blank, in order; [] when the reply does not fit."""
    data = _ask(model, "fill_blank", "A line of text from a Game Boy game. Each _ stands for one hidden tile: a letter, digit or punctuation mark, or two characters (for example 's).",
                f'Line: "{line}". Give the characters under the {blanks} blank(s), in order.',
                schema={"type": "object", "required": ["chars"], "properties": {"chars": {"type": "array", "items": {"type": "string"}}}}, max_tokens=READ_TOKENS)
    chars = data.get("chars") if data else None
    return chars if isinstance(chars, list) and len(chars) == blanks and all(isinstance(c, str) and 1 <= len(c) <= 2 for c in chars) else []


def which(model, frame, question):
    """The number the model answers to a pick-one question about a numbered frame, or None."""
    data = _ask(model, "which", "Answer about this Game Boy frame.", question, [frame], {"type": "object", "required": ["n"], "properties": {"n": {"type": "integer"}}})
    n = data.get("n") if data else None
    return n if isinstance(n, int) else None


def label_layout(model, frame, readouts=()):
    """(kind of screen, {n: (owner, label)}): the kind is "other" when the answer is not one of LAYOUTS. `readouts` describes the boxed and numbered
    candidates on the frame (and a menu, named in the question); the names keep only valid numbers, owners and labels."""
    ask = "Which layout is shown?" + (" Also name each numbered readout: " + "; ".join(f"{n}: {r}" for n, r in enumerate(readouts, 1)) +
                                      ". owner: you (what the player controls; in a fight its panel is the lower one), enemy (the opponent; in a fight its panel is the upper one), or none; label: what it measures." if readouts else "")
    item = {"type": "object", "required": ["n", "owner", "label"], "properties": {"n": {"type": "integer"}, "owner": {"enum": list(OWNERS)}, "label": {"enum": list(LABELS)}}}
    schema = {"type": "object", "required": ["layout"], "properties": {"layout": {"enum": list(LAYOUTS)}, **({"items": {"type": "array", "items": item}} if readouts else {})}}
    data = _ask(model, "label_layout", "Name the kind of screen this Game Boy frame shows.", ask, [frame], schema)
    layout = data.get("layout") if data else None
    items = data.get("items") if data else None
    names = {i["n"]: (i["owner"], i["label"]) for i in items if isinstance(i, dict) and i.get("owner") in OWNERS and i.get("label") in LABELS and isinstance(i.get("n"), int)} if isinstance(items, list) else {}
    return (layout if layout in LAYOUTS else "other"), names


def caption(model, frame, what="place"):
    """At most 12 words on what the place (or person, or object: `what`) on the frame looks like; "" when there is no reply."""
    data = _ask(model, "caption", f"Describe the {what} shown in this top-down Game Boy frame in at most 12 words.", f"What does this {what} look like?", [frame],
                {"type": "object", "required": ["caption"], "properties": {"caption": {"type": "string"}}}, max_tokens=40)
    text = data.get("caption") if data else None
    return " ".join(text.split()[:12]) if isinstance(text, str) else ""
