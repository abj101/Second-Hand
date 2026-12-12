from dataclasses import dataclass, field

BUTTONS = ["UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START", "SELECT"]
DIRS = BUTTONS[:4]
SIDES = ("north", "east", "south", "west")
VERBS = ("press", "walk_to", "step", "use", "explore", "pick", "type", "recall", "go")


ACTION_LINES = ["Actions (a list of up to 5, run in order):",  # in the system prompt, not the state: the same start on every call (the prefix cache)
                "  press keys: presses raw buttons in order, up to 6 of UP DOWN LEFT RIGHT A B START SELECT (B closes a menu).",
                "  walk_to mark (or x y): walks over known floor to a marked cell of the map (+1, p2, A; a way-out letter walks through it), round stairs and mats on the way. Prefer marks to x,y.",
                "  go place: walks over known ways out to another place you have been (an id from the Places list), then stops there.",
                "  step dir n: walks straight n steps (1-9) in dir (UP, DOWN, LEFT, RIGHT); stops at a wall, a text or a cut.",
                "  use dir: faces dir and presses A once (talk, read, check: walk_to next to it first).",
                "  explore [place] [side]: walks to untried edges and presses out of them, one after another (moves only, never A). With no place: this place's nearest, or when nothing is left here, the nearest place that has some (the Places list says what is left where). With a place and a side (north, east, south, west): goes there first and tries only that side.",
                "  pick row: picks the menu row with that text (menus only).",
                "  type text: types a name on a name-entry screen, then confirms (name entry only).",
                "  recall query: searches your notes, the game's texts and the names you know for the words given; presses nothing and ends the list (the hits show on the next state)."]
LIST_SYSTEM = ("You play a video game. Read the state, decide what to do next and do it. The Screen line says what kind of screen you are on (a place, a menu, a battle menu, a still screen) and how it works: act for that kind of screen. When the measured outcomes contradict what you expected (you stopped beside the target, bumped, or got nothing new 3 times), try another way instead of repeating it. The map, the Where line and the action results are measured: trust them over what you remember of the game. "
               "You also get the current screen, unmarked: it shows the 10 x 9 cells around you, you are the character in column 5, row 5 from the top left, so a cell k columns right and j rows down of you on the screen is k, j from @ on the map. "
               "Look at the screen to tell what each * mark and each place is: nobody else names them for you. You keep your own goal: set it from what the game said and change it when the game gives a new one. "
               "When the state shows instructions from your user, follow them: they come before your own goal and plans. "
               'Reply with only one JSON object: {"note": "one sentence plan", "actions": [...]} with 1 to 5 actions, run in order. '
               'Action forms: {"do":"press","keys":[1-6 of UP DOWN LEFT RIGHT A B START SELECT]}, {"do":"walk_to","mark":"+1"} or {"do":"walk_to","x":int,"y":int}, {"do":"go","place":"a3"}, '
               '{"do":"step","dir":"UP|DOWN|LEFT|RIGHT","n":1-9}, {"do":"use","dir":"UP|DOWN|LEFT|RIGHT"}, {"do":"explore"} or {"do":"explore","place":"a4","side":"north"}, '
               '{"do":"pick","row":"text of a menu row"}, {"do":"type","text":"NAME"}, {"do":"recall","query":"words"}. '
               'Optional "remember": one fact under 100 characters worth keeping for later. Optional "goal": your goal in one sentence, when it is new or changed (shown back to you until you change it). '
               'Optional "place_name": a short name for the place you are in, once you know what it is (shown wherever the place appears). '
               "The list stops early when something happens (text, a new place, a battle, a bump); then you see the new state. "
               + "\n".join(ACTION_LINES))
LIST_SCHEMA = {"type": "object", "required": ["note", "actions"], "properties": {
    "note": {"type": "string"}, "remember": {"type": "string"}, "goal": {"type": "string"}, "place_name": {"type": "string"},
    "actions": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "object", "required": ["do"], "properties": {
        "do": {"enum": list(VERBS)}, "keys": {"type": "array", "maxItems": 6, "items": {"enum": BUTTONS}},
        "x": {"type": "integer"}, "y": {"type": "integer"}, "dir": {"enum": DIRS}, "n": {"type": "integer"},
        "row": {"type": "string"}, "text": {"type": "string"}, "query": {"type": "string"}, "mark": {"type": "string"}, "place": {"type": "string"}}}}}}


@dataclass
class Decision:
    note: str; calls: int; ms: float; actions: list = field(default_factory=list)  # actions: the reply's, in order
    remember: str = ""  # a fact for the notes (under 100 characters), '' when none
    goal: str = ""; place_name: str = ""  # the actor's own goal and its name for the place it is in, '' when not given



GAME_BRIEF = ("The game is Pokémon Red for the Game Boy, a top-down role-playing game. You walk a grid one cell at a time with UP, DOWN, LEFT and RIGHT. "
              "A talks to the person you face, reads a sign or confirms; B cancels or goes back; START opens the menu. Text boxes advance with A. "
              "Walking onto a door mat or stairs, or off the edge of an outdoor map, takes you to another place. Battles and menus are chosen with the arrow keys and A. "
              'When the game asks for your name, pick the row "RED" (not NEW NAME).')
BRIEFS = {"Pokémon Red": GAME_BRIEF, "Pokemon Red": GAME_BRIEF}  # --game value -> brief; an unknown game gets no brief (no lore)


def game_brief(game) -> str:
    """The brief for a --game value (case-insensitive), '' when the game has none."""
    return next((v for k, v in BRIEFS.items() if k.casefold() == (game or "").strip().casefold()), "")


def _system(base, game):
    brief = game_brief(game)
    return base + (f" {brief}" if brief else "")


def _int(v): return isinstance(v, int) and not isinstance(v, bool)


def _action(a):
    """The action normalised to exactly its own keys (step's n clamped to 1..9), or None when malformed."""
    if not isinstance(a, dict): return None
    do = a.get("do")
    if do == "press":
        keys = a.get("keys")
        return {"do": do, "keys": list(keys)} if isinstance(keys, list) and 1 <= len(keys) <= 6 and all(k in BUTTONS for k in keys) else None
    if do == "walk_to" and isinstance(a.get("mark"), str) and a["mark"].strip(): return {"do": do, "mark": a["mark"].strip()}
    if do == "walk_to": return {"do": do, "x": a["x"], "y": a["y"]} if _int(a.get("x")) and _int(a.get("y")) else None
    if do == "go": return {"do": do, "place": a["place"].strip()} if isinstance(a.get("place"), str) and a["place"].strip() else None
    if do == "step": return {"do": do, "dir": a["dir"], "n": min(9, max(1, a["n"]))} if a.get("dir") in DIRS and _int(a.get("n")) else None
    if do == "use": return {"do": do, "dir": a["dir"]} if a.get("dir") in DIRS else None
    if do == "explore": return {"do": do, **({"place": a["place"].strip()} if isinstance(a.get("place"), str) and a["place"].strip() else {}), **({"side": a["side"]} if a.get("side") in SIDES else {})}
    if do == "recall":
        query = a.get("query")
        return {"do": do, "query": query.strip()} if isinstance(query, str) and query.strip() else None
    if do in ("pick", "type"):
        key = "row" if do == "pick" else "text"
        text = a.get(key)
        return {"do": do, key: text.strip()} if isinstance(text, str) and text.strip() else None
    return None


def _listed(data):
    """(note, actions, problem): the first 5 well-formed actions of a list reply, in order; `problem` says what is wrong when there are none."""
    if not isinstance(data, dict): return "", [], "Your reply was not a JSON object."
    if not isinstance(data.get("note"), str): return "", [], "note must be a string."
    raw = data.get("actions")
    acts = [a for a in (_action(x) for x in raw) if a][:5] if isinstance(raw, list) else []
    return data["note"][:200], acts, "" if acts else "actions must be a list of 1 to 5 actions of the forms named in the instructions."


BRIEFING = ("Your user's briefing for this run (it holds for the whole run: use the part that fits where you are now; "
            "where it says what a control does, that comes before the game notes above):")


def act_list(model, state: str, images=(), game="", brief="") -> Decision | None:
    """One list of primitive actions from the model for a game state (`images`: the screenshot to send along). A reply with no valid action gets one retry that names the problem; a second failure gives None.
    `brief`: the user's instruction file, in the system prompt (the same on every call, so the prefix cache keeps it)."""
    calls, ms, user, problem = 0, 0.0, state, ""
    system = _system(LIST_SYSTEM, game) + (f"\n{BRIEFING}\n{brief.strip()}" if brief.strip() else "")
    for attempt in range(2):
        if attempt: user = state + "\n" + problem
        reply = model.ask(system, user, list(images), LIST_SCHEMA, role="decide")
        calls += 1; ms += reply.ms
        note, acts, problem = _listed(reply.data)
        if not problem:
            text = lambda k, cap: v.strip()[:cap] if isinstance(v := reply.data.get(k), str) else ""
            return Decision(note=note, calls=calls, ms=ms, actions=acts, remember=text("remember", 100), goal=text("goal", 150), place_name=text("place_name", 30))
    return None
