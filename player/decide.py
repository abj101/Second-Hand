from dataclasses import dataclass

BUTTONS = ["UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START", "SELECT"]

SYSTEM = ("You play a video game one decision at a time. Each turn you get a goal and a numbered list of options. "
          'Reply with only one JSON object: {"do": <option number>, "note": "one sentence why"}. '
          'Only for a press-buttons option add "keys": up to 6 buttons. Never repeat an option that just changed nothing.')
SCHEMA = {"type": "object", "required": ["do", "note"], "properties": {
    "do": {"type": "integer"}, "note": {"type": "string"},
    "keys": {"type": "array", "maxItems": 6, "items": {"enum": BUTTONS}}}}

@dataclass
class Decision:
    do: int; note: str; keys: list[str]; calls: int; ms: float

def _problem(data, n_options: int) -> str:
    """Empty when the reply is a valid decision, else the message sent back on the retry."""
    if not isinstance(data, dict): return "Your reply was not a JSON object."
    do = data.get("do")
    if not isinstance(do, int) or isinstance(do, bool) or not 1 <= do <= n_options:
        return f"do must be an option number from 1 to {n_options}."
    if not isinstance(data.get("note"), str): return "note must be a string."
    if "keys" in data and not (isinstance(data["keys"], list) and all(k in BUTTONS for k in data["keys"])):
        return "keys must be a list of valid button names."
    return ""


def decide(model, card: str, n_options: int, images=()) -> Decision | None:
    """One decision from the model (`images`: screenshots to send along). A malformed reply gets one retry that names the problem; a second failure gives None."""
    calls, ms, user, problem = 0, 0.0, card, ""
    for attempt in range(2):
        if attempt: user = card + "\n" + problem
        reply = model.ask(SYSTEM, user, list(images), SCHEMA, role="decide")
        calls += 1; ms += reply.ms
        problem = _problem(reply.data, n_options)
        if not problem:
            data = reply.data
            return Decision(do=data["do"], note=data["note"][:200],
                            keys=list(data.get("keys", []))[:6], calls=calls, ms=ms)
    return None
