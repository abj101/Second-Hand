from dataclasses import dataclass, field

DIRS = ("UP", "DOWN", "LEFT", "RIGHT")
SIDES = ("north", "east", "south", "west")
CONTROL = {"confirm": "A", "back": "B", "open_menu": "START", "swap": "SELECT"}  # action -> the button it presses (code owns which button does it)
OFFER = {"world": ("walk_to", "step", "use", "check", "explore", "confirm", "back", "open_menu"), "menu": ("pick", "scroll", "back", "swap"), "grid": ("type", "back"), "text": ("confirm", "back"), "picture": ("confirm", "back")}  # what each screen kind offers the decider
VERBS = tuple(dict.fromkeys(v for verbs in OFFER.values() for v in verbs))
# The forms as one line, then each action in plain words: on 23 logged walking screens explore was chosen 22 times with this layout and 3 times with each form merged into its
# (shorter) description; without the side, "explore south" became a step DOWN 1 into the wall (long_3).
FORM = {
    "walk_to": '{"do":"walk_to","mark":"+1"} or {"do":"walk_to","x":int,"y":int}',
    "step": '{"do":"step","dir":"UP|DOWN|LEFT|RIGHT","n":1-9}',
    "use": '{"do":"use","dir":"UP|DOWN|LEFT|RIGHT"}',
    "check": '{"do":"check","mark":"*1"}',
    "explore": '{"do":"explore"} or {"do":"explore","place":"a4","side":"north"}',
    "pick": '{"do":"pick","row":"text of a menu row"}',
    "scroll": '{"do":"scroll","dir":"UP|DOWN"}',
    "type": '{"do":"type","text":"NAME"}',
    **{v: f'{{"do":"{v}"}}' for v in CONTROL},
}
MEANS = {
    "walk_to": "walk_to mark (or x y): walks over known floor to a marked cell of the map (+1, A; a way-out letter walks through it), round stairs and mats on the way. Prefer marks to x,y. Not for a person or a thing: they move or need facing, use check.",
    "step": "step dir n: walks straight n steps (1-9) in dir (UP, DOWN, LEFT, RIGHT); stops at a wall, a text or a cut.",
    "use": "use dir: faces dir and talks, reads or takes what is there (walk_to next to it first).",
    "check": "check mark: the way to a person or thing (p2, *1): goes to it, follows it when it walks, faces it and talks, reads or takes it, all in one action.",
    "explore": ("explore [place] [side]: walks to untried edges and presses out of them, one after another, and checks what it comes by (reads signs, talks to people, tries things it does not know yet). With no place: this place's nearest, or when nothing is left here, the nearest place "
                "that has some (the Places list says what is left where). With a place and a side (north, east, south, west): goes there first and tries only that side. A name from a sign is a place too: a part of this one, or one not found yet (it heads the way that place likely lies)."),
    "pick": "pick row: chooses the menu row with that text.",
    "scroll": "scroll dir: moves the cursor one row, to see more of a long list.",
    "type": "type text: types a name on a name-entry screen and confirms it.",
    "confirm": "confirm: goes on: says yes, advances a text or a still screen, talks to what you face.",
    "back": "back: cancels or closes the menu you are in.",
    "open_menu": "open_menu: opens the game menu (party, items, save).",
    "swap": "swap: marks the menu row under the cursor to change its place in the list.",
}
LIST_SYSTEM = ("You play a video game. Read the state, decide what to do next and do it. The Screen line says what kind of screen you are on (a place, a menu, a battle menu, a still screen) and how it works: act for that kind of screen. When the measured outcomes contradict what you expected (you stopped beside the target, bumped, or got nothing new 3 times), try another way instead of repeating it. The map, the Where line and the action results are measured: trust them over what you remember of the game. "
               "You also get the current screen, unmarked: it shows the 10 x 9 cells around you, you are the character in column 5, row 5 from the top left, so a cell k columns right and j rows down of you on the screen is k, j from @ on the map. "
               "Look at the screen to tell what each * mark and each place is: nobody else names them for you. You keep your own goal: set it from what the game said and change it when the game gives a new one. "
               "When the state shows instructions from your user, follow them: they come before your own goal and plans. "
               'Reply with only one JSON object: {"note": "one sentence plan", "actions": [...]} with 1 to 5 actions, run in order. '
               'Action forms: {forms}. Optional "goal": your goal in one sentence, when it is new or changed (shown back to you until you change it). '
               'Optional "place_name": a short name for the place you are in, once you know what it is (shown wherever the place appears). '
               "The list stops early when something happens (text, a new place, a battle, a bump); then you see the new state. ")


def schema(screen="world", rows=(), places=(), marks=(), reminder=False):
    """The reply's JSON schema on one screen kind: one form per action the screen offers, with exactly its own arguments, all required. rows, places and marks are enums when given (no duplicates). reminder: the reply also gives the reason and the answer for a due reminder (done, doing it now, not yet).
    One shared argument list let a step leave out n: the model fills fields in the listed order, so after dir it could not go back to n, and 6 replies in a row were invalid (long_2)."""
    text, num, one = {"type": "string"}, {"type": "integer"}, lambda values: {"enum": list(dict.fromkeys(values))}
    args = {"walk_to": [*([{"mark": one(marks)}] if marks else []), {"x": num, "y": num}], "step": [{"dir": one(DIRS), "n": num}], "use": [{"dir": one(DIRS)}], "check": [{"mark": one(checks)}] if (checks := [m for m in marks if m[:1] in "*!pso"]) else [],
            "explore": [{}, *([{"place": one(places)}, {"place": one(places), "side": one(SIDES)}] if places else []), {"side": one(SIDES)}], "pick": [{"row": one(rows) if rows else text}], "scroll": [{"dir": one(("UP", "DOWN"))}], "type": [{"text": text}]}
    forms = [{"type": "object", "required": ["do", *props], "properties": {"do": {"enum": [verb]}, **props}} for verb in OFFER[screen] for props in args.get(verb, [{}])]
    props = {"note": text, "goal": text, "place_name": text, "actions": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"anyOf": forms}}}
    if reminder: props = {"reminder_seen": text, "reminder": {"enum": list(ANSWER)}, **props}  # what the state shows comes before the answer
    return {"type": "object", "required": [*(["reminder_seen", "reminder"] if reminder else []), "note", "actions"], "properties": props}


@dataclass
class Decision:
    note: str; calls: int; ms: float; actions: list = field(default_factory=list)  # actions: the reply's, in order
    goal: str = ""; place_name: str = ""; reminder: str | None = None  # the actor's own goal, its name for the place it is in, and the answer for a due reminder (None when not asked, '' when not given)


REMINDER = ' A Reminder line is something you set for yourself and must deal with: "reminder_seen" is what the state shows about it (one short sentence), then "reminder" says where it stands.'
ANSWER = {"not carried out yet": "not yet", "working on it with these actions": "doing it now", "carried out: the state shows it done": "done"}  # the answers spelled out: with bare done / doing it now / not yet and a reason first, gemma put the answer in the reason and 'done' in the answer (25 of 33 replayed 'done's; 21 of 27 on an errand never carried out); spelled out 6 of 27 (plans/exp/e10)  # only when a due reminder is shown (player/intents.py)

GAME_BRIEF = ("The game is Pokémon Red for the Game Boy, a top-down role-playing game. You walk a grid one cell at a time. "
              "Walking onto a door mat or stairs, or off the edge of an outdoor map, takes you to another place. "
              "When the game asks for a name (yours, then your rival's), pick any of the names listed in the menu (not NEW NAME).")
BRIEFS = {"Pokémon Red": GAME_BRIEF, "Pokemon Red": GAME_BRIEF}  # --game value -> brief; an unknown game gets no brief (no lore)


def game_brief(game) -> str:
    """The brief for a --game value (case-insensitive), '' when the game has none."""
    return next((v for k, v in BRIEFS.items() if k.casefold() == (game or "").strip().casefold()), "")


def _int(v): return isinstance(v, int) and not isinstance(v, bool)


def _action(a):
    """The action normalised to exactly its own keys (step's n clamped to 1..9), or None when malformed. Any verb of VERBS passes: act refuses the ones this screen does not offer."""
    if not isinstance(a, dict): return None
    do = a.get("do")
    if do in CONTROL: return {"do": do}
    if do == "scroll": return {"do": do, "dir": a["dir"]} if a.get("dir") in ("UP", "DOWN") else None
    if do == "walk_to" and isinstance(a.get("mark"), str) and a["mark"].strip(): return {"do": do, "mark": a["mark"].strip()}
    if do == "walk_to": return {"do": do, "x": a["x"], "y": a["y"]} if _int(a.get("x")) and _int(a.get("y")) else None
    if do == "step": return {"do": do, "dir": a["dir"], "n": min(9, max(1, a["n"]))} if a.get("dir") in DIRS and _int(a.get("n")) else None
    if do == "check": return {"do": do, "mark": a["mark"].strip()} if isinstance(a.get("mark"), str) and a["mark"].strip() else None
    if do == "use": return {"do": do, "dir": a["dir"]} if a.get("dir") in DIRS else None
    if do == "explore": return {"do": do, **({"place": a["place"].strip()} if isinstance(a.get("place"), str) and a["place"].strip() else {}), **({"side": a["side"]} if a.get("side") in SIDES else {})}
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


def system(screen, game="", brief="", reminder=False):
    """The system prompt for one screen kind: the rules, the lines of the actions this screen offers, the game brief, then the user's briefing, then the reminder line when asked. The same on every call of a run for a screen (the prefix cache keeps it)."""
    text = LIST_SYSTEM.replace("{forms}", ", ".join(FORM[v] for v in OFFER[screen])) + "Actions (a list of up to 5, run in order):\n" + "\n".join(f"  {MEANS[v]}" for v in OFFER[screen])
    if game_brief(game): text += f"\n{game_brief(game)}"
    return text + (f"\n{BRIEFING}\n{brief.strip()}" if brief.strip() else "") + (REMINDER if reminder else "")


def act_list(model, state: str, images=(), game="", brief="", screen="world", rows=(), places=(), marks=(), ask_done=False) -> Decision | None:
    """One list of primitive actions from the model for a game state (`images`: the screenshot to send along). A reply with no valid action gets one retry that names the problem; a second failure gives None.
    `screen`, `rows`, `places`, `marks`: what the screen offers (card.offer), the prompt's lines and the reply's enums. `brief`: the user's instruction file, in the system prompt.
    `ask_done`: a due reminder is shown, so the reply also says whether it was carried out (Decision.reminder)."""
    calls, ms, user, problem = 0, 0.0, state, ""
    text, sch = system(screen, game, brief, ask_done), schema(screen, rows, places, marks, ask_done)
    for attempt in range(2):
        if attempt: user = state + "\n" + problem
        reply = model.ask(text, user, list(images), sch, role="decide")
        calls += 1; ms += reply.ms
        note, acts, problem = _listed(reply.data)
        if not problem:
            text_of = lambda k, cap: v.strip()[:cap] if isinstance(v := reply.data.get(k), str) else ""
            return Decision(note=note, calls=calls, ms=ms, actions=acts, goal=text_of("goal", 150), place_name=text_of("place_name", 30), reminder=ANSWER.get(text_of("reminder", 60), text_of("reminder", 20)) if ask_done else None)
    return None
