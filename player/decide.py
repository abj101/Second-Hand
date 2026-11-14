import re
from dataclasses import dataclass

BUTTONS = ["UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START", "SELECT"]

SYSTEM = ("You play a video game one decision at a time. Each turn you get a goal and a numbered list of options. "
          'Reply with only one JSON object: {"do": <option number>, "note": "one sentence why"}. '
          'Only for a press-buttons option add "keys": up to 6 buttons. For the grid option add "cell": a letter A-J and a number 1-9 from the gridded picture. Never repeat an option that just changed nothing.')
SCHEMA = {"type": "object", "required": ["do", "note"], "properties": {
    "do": {"type": "integer"}, "note": {"type": "string"}, "cell": {"type": "string"},
    "keys": {"type": "array", "maxItems": 6, "items": {"enum": BUTTONS}}}}
CELL_SCHEMA = {**SCHEMA, "required": ["do", "note", "cell"]}

@dataclass
class Decision:
    do: int; note: str; keys: list[str]; calls: int; ms: float; cell: str = ""

CELL = re.compile(r"^[A-J][1-9]$")


def _problem(data, n_options: int, cell_option=None) -> str:
    """Empty when the reply is a valid decision, else the message sent back on the retry."""
    if not isinstance(data, dict): return "Your reply was not a JSON object."
    do = data.get("do")
    if not isinstance(do, int) or isinstance(do, bool) or not 1 <= do <= n_options:
        return f"do must be an option number from 1 to {n_options}."
    if not isinstance(data.get("note"), str): return "note must be a string."
    if "keys" in data and not (isinstance(data["keys"], list) and all(k in BUTTONS for k in data["keys"])):
        return "keys must be a list of valid button names."
    if do == cell_option and not (isinstance(data.get("cell"), str) and CELL.match(data["cell"].strip().upper())):
        return 'cell must be a letter A-J and a number 1-9 from the grid, like "C4".'
    return ""


def decide(model, card: str, n_options: int, images=(), cell_option=None) -> Decision | None:
    """One decision from the model (`images`: screenshots to send along). A malformed reply gets one retry that names the problem; a second failure gives None."""
    calls, ms, user, problem = 0, 0.0, card, ""
    for attempt in range(2):
        if attempt: user = card + "\n" + problem
        reply = model.ask(SYSTEM, user, list(images), CELL_SCHEMA if cell_option else SCHEMA, role="decide")  # with the grid option on the card, "cell" is required: constrained decoding then always fills it
        calls += 1; ms += reply.ms
        problem = _problem(reply.data, n_options, cell_option)
        if not problem:
            data = reply.data
            return Decision(do=data["do"], note=data["note"][:200],
                            keys=list(data.get("keys", []))[:6], calls=calls, ms=ms, cell=str(data.get("cell", "")).strip().upper())
    return None
