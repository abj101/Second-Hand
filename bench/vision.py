"""Vision planner arms: one model sees the screen (with a cell grid), keeps the goal as ordered steps, and acts.

Arms differ only in model, whether the game's name and outside knowledge are allowed, and who turns the plan
into buttons (the model itself, the tile executor, or a second local model).
"""
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

COLS, ROWS, SCALE, MARGIN = 10, 9, 3, 18
BUTTONS = ["UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START", "SELECT"]


@dataclass(frozen=True)
class Arm:
    name: str
    model: str
    knowledge: bool = False      # tell it the game's name and to use what it knows
    executor: str = "tile"       # "tile": model picks a cell, code walks; "press": model presses buttons itself
    actor: str | None = None     # a second (local) model that turns the planner's instruction into an action


ARMS = {a.name: a for a in [
    Arm("a1", "gemma4:31b-cloud", executor="press"),
    Arm("a1k", "gemma4:31b-cloud", knowledge=True, executor="press"),
    Arm("a3", "gemma4:31b-cloud"),
    Arm("a3k", "gemma4:31b-cloud", knowledge=True),
    Arm("a3q", "qwen3.5:cloud"),
    Arm("a2", "gemma4:31b-cloud", actor="qwen3-vl:4b-instruct-q4_K_M"),
    Arm("a2k", "gemma4:31b-cloud", knowledge=True, actor="qwen3-vl:4b-instruct-q4_K_M"),
    Arm("a4", "qwen3-vl:4b-instruct-q4_K_M"),
    Arm("a4k", "qwen3-vl:4b-instruct-q4_K_M", knowledge=True),
    Arm("a4q9", "qwen3.5:9b-q4_K_M"),
    Arm("a3m", "minimax-m3:cloud"),
]}


def gridded(frame: Image.Image, player=(4, 4)) -> Image.Image:
    """Upscale, draw the cell grid with column numbers on top and row numbers at left, outline the player's cell."""
    w, h = frame.width * SCALE, frame.height * SCALE
    cw, ch = w / COLS, h / ROWS
    out = Image.new("RGB", (w + MARGIN, h + MARGIN), "white")
    out.paste(frame.convert("RGB").resize((w, h), Image.NEAREST), (MARGIN, MARGIN))
    d = ImageDraw.Draw(out)
    for c in range(COLS + 1): d.line([(MARGIN + c * cw, MARGIN), (MARGIN + c * cw, MARGIN + h)], fill=(220, 0, 0))
    for r in range(ROWS + 1): d.line([(MARGIN, MARGIN + r * ch), (MARGIN + w, MARGIN + r * ch)], fill=(220, 0, 0))
    for c in range(COLS): d.text((MARGIN + c * cw + cw / 2 - 3, 3), str(c), fill="black")
    for r in range(ROWS): d.text((5, MARGIN + r * ch + ch / 2 - 5), str(r), fill="black")
    x, y = MARGIN + player[0] * cw, MARGIN + player[1] * ch
    d.rectangle([x, y, x + cw, y + ch], outline=(0, 90, 255), width=3)
    return out


def system_prompt(arm: Arm, game: str, controls: str) -> str:
    lines = ["You play a video game from screenshots and make steady progress toward your goal.",
             f"The screenshot has a grid of {COLS} columns (0-{COLS - 1}, numbered on top) and {ROWS} rows "
             f"(0-{ROWS - 1}, numbered at left); the player stands in the blue-outlined cell.",
             "Keep a plan: the goal broken into short ordered steps, each with a done_when you could see on screen. "
             "Each turn, say whether the current step is done; give new remaining steps only when the plan must change "
             "(first turn, a step failed, or new text changes things), otherwise leave steps empty."]
    lines.append(f"The game is {game}. Use everything you know about this game (its world, maps, characters and "
                 "how players usually progress) to plan and to choose actions." if arm.knowledge else
                 "You may not know this game: rely on what the screen and its text show, and explore sensibly.")
    if arm.actor:
        lines.append("Another player executes your plan: give one short, concrete instruction for the next action, "
                     "naming what to walk to or which button to press, in terms of the visible screen.")
    elif arm.executor == "tile":
        lines.append('Act with "go": a cell [column, row] to walk to (the player walks there, going around walls it bumps '
                     'into, and stops early if anything happens; give your own cell to stay put), and "press": up to 6 buttons '
                     'pressed after walking (an empty list to press nothing). '
                     "To talk to or use something, go to the cell next to it, then press the direction that faces it, then A. "
                     "Press A only to talk, read, use what you face, or advance text; walking needs no A.")
    else:
        lines.append('Act with "press": up to 6 buttons in order; one direction press moves the player one cell.')
    if controls: lines.append("Controls and notes: " + controls)
    action = ('"instruction": "next action in words"' if arm.actor else
              '"go": [column, row], "press": []' if arm.executor == "tile" else '"press": ["UP"]')
    lines.append('Reply with only one compact JSON object, no prose or code fence: {"screen": "world|dialogue|menu|battle|other", '
                 '"text": "text you read on screen", "step_done": true|false, "steps": [{"goal": "...", "done_when": "..."}] or [], '
                 f'"why": "one sentence", {action}}}')
    return "\n".join(lines)


def schema(arm: Arm) -> dict:
    props = {"screen": {"type": "string", "enum": ["world", "dialogue", "menu", "battle", "other"]},
             "text": {"type": "string"}, "step_done": {"type": "boolean"},
             "steps": {"type": "array", "maxItems": 6, "items": {"type": "object", "properties": {
                 "goal": {"type": "string"}, "done_when": {"type": "string"}}, "required": ["goal", "done_when"]}},
             "why": {"type": "string"}}
    act = ["instruction"] if arm.actor else ["go", "press"] if arm.executor == "tile" else ["press"]
    if arm.actor: props["instruction"] = {"type": "string"}
    else:
        props["press"] = {"type": "array", "maxItems": 6, "items": {"type": "string", "enum": BUTTONS}}
        if arm.executor == "tile": props["go"] = {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer"}}
    return {"type": "object", "properties": props, "required": ["screen", "step_done", "steps", "why", *act]}


ACTOR_SYSTEM = ("You control the player in a video game. The screenshot has a grid of columns (numbered on top) and rows "
                "(numbered at left); the player is in the blue-outlined cell. Carry out the instruction with one action: "
                '"go": a cell [column, row] to walk to, and/or "press": up to 6 buttons pressed after walking.')
ACTOR_SCHEMA = {"type": "object", "properties": {
    "go": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer"}},
    "press": {"type": "array", "maxItems": 6, "items": {"type": "string", "enum": BUTTONS}}}, "required": ["go", "press"]}


@dataclass
class Ledger:
    """The goal as ordered steps with done-conditions; one current step; recent outcomes and text read."""
    goal: str
    steps: list = field(default_factory=list)
    cursor: int = 0
    recent: list = field(default_factory=list)
    texts: list = field(default_factory=list)
    still: int = 0   # decisions in a row that changed nothing on screen

    def update(self, reply: dict) -> None:
        if reply.get("step_done") and self.cursor < len(self.steps): self.cursor += 1
        new = [s for s in reply.get("steps") or [] if isinstance(s, dict) and s.get("goal")]
        if new: self.steps = self.steps[:self.cursor] + new
        text = " ".join(str(reply.get("text") or "").split())
        if text and text not in self.texts[-3:]: self.texts = (self.texts + [text])[-8:]

    def record(self, decision: int, action: str, outcome: str, changed: bool) -> None:
        self.still = 0 if changed else self.still + 1
        self.recent = (self.recent + [f"turn {decision}: {action} -> {outcome}"])[-6:]

    def render(self) -> str:
        plan = [f"{i + 1}. [{'done' if i < self.cursor else 'current' if i == self.cursor else 'next'}] {s['goal']} "
                f"(done when: {s.get('done_when', '?')})" for i, s in enumerate(self.steps) if i >= self.cursor - 2] or ["(no plan yet: make one)"]
        parts = [f"Goal: {self.goal}", "Plan:", *plan,
                 "Text read so far: " + (" | ".join(self.texts) or "none"),
                 "Recent turns: " + ("; ".join(self.recent) or "none")]
        if self.still >= 4: parts.append(f"Nothing on screen has changed for {self.still} turns: the last actions are not working, change the approach.")
        return "\n".join(parts)


def decide(arm: Arm, planner, actor, ledger: Ledger, frame: Image.Image, game: str, controls: str) -> dict:
    """One decision: returns {"go": [c, r] | None, "press": [...], "reply": planner reply, "calls": n}."""
    image = gridded(frame)
    def ask(model, system, user, shape, role):  # one retry when the reply is not a JSON object
        data = model.ask(system, user, [image], shape, role=role).data
        if data is None: data = model.ask(system, user + "\nYour last reply was not a JSON object. Reply with only the JSON object.", [image], shape, role=role).data; ask.n += 1
        ask.n += 1
        return data or {}
    ask.n = 0
    reply = ask(planner, system_prompt(arm, game, controls), ledger.render(), schema(arm), "plan")
    ledger.update(reply)
    act = reply
    if arm.actor:
        act = ask(actor, ACTOR_SYSTEM + ' Reply with only a JSON object: {"go": [column, row], "press": []}.',
                  f"Instruction: {reply.get('instruction') or 'continue'}", ACTOR_SCHEMA, "act")
    calls = ask.n
    go = act.get("go") if arm.executor == "tile" or arm.actor else None
    go = [int(v) for v in go] if isinstance(go, list) and len(go) == 2 and all(isinstance(v, (int, float)) for v in go) else None
    press = [str(b).upper() for b in act.get("press") or [] if str(b).upper() in BUTTONS][:6]
    return {"go": go, "press": press, "reply": reply, "calls": calls}
