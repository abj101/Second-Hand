"""Teacher: one model call per question. Each function returns plain values; the caller stores them as source "guess"."""
from PIL import Image, ImageDraw

from player.signs import NAMES
from player.things import KINDS

LAYOUTS = ("world", "dialogue", "menu", "battle", "other")
OWNERS, LABELS, READ_TOKENS = ("you", "enemy", "none"), ("health", "level", "money", "move", "item", "name", "other"), 200  # READ_TOKENS: output cap of read_text


def _ask(model, role, system, user, images=(), schema=None, **options):
    """The reply's data dict, or None when there is no reply or no dict."""
    data = getattr(model.ask(system, user, list(images), schema, role=role, **options), "data", None)
    return data if isinstance(data, dict) else None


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


def name_thing(model, view, zoom=8):
    """(kind, text) of the thing in the middle cell of `view`, a close-up of it and the two cells around it (Map.close_up); ("", "") without a valid kind. `text`: the letters written in that tile,
    kept only with 2 or more letters, else "". The close-up and the description asked for first carry the answer: on 34 areas no run had visited, a sign was named one 14 of 31 times this way and 4 of 32 from the whole screen with the sign boxed."""
    a, b = (view.width // 2 - 8) * zoom, (view.width // 2 + 8) * zoom
    view = view.convert("RGB").resize((view.width * zoom, view.height * zoom), Image.NEAREST)
    ImageDraw.Draw(view).rectangle([a - 4, a - 4, b + 3, b + 3], outline=(255, 0, 0), width=4)
    data = _ask(model, "name_thing", "Answer about this picture.", "This is a close-up from a top-down video game; each thing is a small square tile. Look only at the tile inside the red box. looks: describe the shapes drawn in that tile in a few words. kind: what the thing is. text: any letters or word written in that tile, exactly as written, or an empty string when there are none.",
                [view], {"type": "object", "required": ["looks", "kind", "text"], "properties": {"looks": {"type": "string"}, "kind": {"enum": list(KINDS)}, "text": {"type": "string"}}}, max_tokens=READ_TOKENS)
    kind = data.get("kind") if data else None
    if kind not in KINDS: return "", ""
    text = data.get("text").strip() if isinstance(data.get("text"), str) else ""
    return kind, (text if sum(c.isalpha() for c in text) >= 2 else "")


def names_in(model, text):
    """[(name, what it names: signs.NAMES)] of the proper names written in a game text, in order; [] when there are none. Asked what a sign names, the model gave the whole text back or called it a tip
    (1 of 23 town and road signs right); asked to list the names, 22 of 23."""
    item = {"type": "object", "required": ["name", "is"], "properties": {"name": {"type": "string"}, "is": {"enum": list(NAMES)}}}
    data = _ask(model, "names_in", "A text from a video game. List the proper names written in it.",
                f'"{text}"\nnames: each proper name in the text, in order, copied exactly as written and no longer than the name itself; [] when there is none. is: what kind of thing the name names.',
                schema={"type": "object", "required": ["names"], "properties": {"names": {"type": "array", "maxItems": 5, "items": item}}}, max_tokens=READ_TOKENS)
    found = data.get("names") if data else None
    return [(i["name"], i["is"]) for i in found if isinstance(i, dict) and isinstance(i.get("name"), str) and i.get("is") in NAMES] if isinstance(found, list) else []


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
