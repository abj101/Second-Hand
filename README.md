# Avatar

An agent that plays Pokémon Red from the screen alone, using a small local model (`gemma4:e4b` via Ollama). No cloud calls at play time. RAM is read only to score runs, never to play.

## Design philosophy

- **The model chooses, code does.** The model never presses keys or invents actions. Code turns the screen into a short numbered list of options; the model picks one; code carries it out and measures what happened.
- **Only measured facts become options.** An exit exists because a press crossed a scene cut there; a wall because a press was blocked. Model guesses are allowed but labelled as guesses (at most 3 per card) and never remove a measured fact.
- **Evidence, not flags.** Every belief (a cell is a wall, this sprite is OAK) is a count read as a majority. Nothing is overwritten or deleted; a contradiction just adds counts the other way.
- **Ask the model once, read with code forever.** A new font glyph, screen layout or HP bar is named by one model call, then recognised by code on every later frame with no call.
- **Pay for novelty only.** Model calls happen on a new decision, a new layout, a new text or a new area, not every frame. Replies are cached by their exact input.
- **Generic.** No Pokémon tables, no map data, no RAM. Everything is learned from pixels, presses and in-game text, so the same loop can learn another game.

## The loop

One decision at a time (`player/run.py`, `play()`):

1. **Observe.** Wait for the screen to settle, then cut it into a 10×9 grid of 16 px cells. Each cell becomes a "look" (a hash of its pixels). Text boxes and menus are found by their ruled borders.
2. **Settle text.** A text box with no choice is advanced by code. The model never sees it.
3. **Update memory.** The map, people and things, text, and quests are updated (see below).
4. **Build the card.** `player/card.py` writes a short situation text plus up to 16 options: walk to an exit, talk to a person, explore unknown ground, pick a menu row, press buttons, and so on.
5. **Decide.** `player/decide.py` asks the model for strict JSON: `{"do": <option>, "note": "why"}`. A bad reply gets one retry that names the problem; three bad decisions in a row end the run.
6. **Act.** `player/act.py` carries the option out: path-finding over the map, pressing keys, reading text as it appears. It stops on a "wake": arrived, blocked, new text, battle, surprise, no progress.
7. **Record.** The journal credits what the decision actually gained (a new area, a new text, a changed HP number). Long trips continue as a "standing order" across decisions without asking the model again.

Every step writes `trace.jsonl`, `presses.jsonl`, `calls.jsonl` and a frame, so the live viewer and the offline checks can replay it.

## How the world is built

**Position without RAM** (`agent/track.py`, `player/senses.py`). The odometer compares consecutive emulator frames to measure how far the screen scrolled. Summed scrolling is the player's position. A black screen means a scene cut and starts a new area at (0, 0).

**The map** (`player/map.py`):
- One coordinate grid per connected area. Each cell stores the look seen there by majority vote, so a passing sprite never becomes a floor tile.
- Every press is an **edge** (area, cell, direction) with a tally of outcomes: moved, blocked or cut. An **exit** is an edge that cut into another area.
- Returning to a known place is recognised by sliding the current view over stored areas until ≥ 80% of the cells agree.
- Names come only from game text (a sign or a line that names the place).
- Routes are planned over tested cells; untested cells cost extra, ranked by a small learned "walkable" net (`player/eyes.py`, trained on the run's own press outcomes).

**What each look does** (`player/looks.py`). For each look and direction: how often it let the player move, blocked, or opened text. This is how "floor", "wall", "door", "sign" and "person" are learned.

**People, places and objects** (`player/records.py`). Linked records with names, looks and where they were seen, plus counted links between them ("OAK said X", "lab is inside Pallet"). A name heard in text is tied to the record the player was facing.

**Leads and quests** (`player/review.py`, `player/quest.py`). Instructions the game gives are quoted verbatim, checked against the text, and linked to a place the player can walk to. The quest log (the current experiment) adds and closes quests from what the game says.

**Across runs** (`player/atlas.py`). Records from many runs merge into an atlas that a new run loads as guesses.

## How things on screen are tracked

- **Sprites vs tiles.** A cell whose look differs from its stable majority is something standing there, not the floor. Nearby sightings across recent decisions are joined into one person, so every animation frame and facing is the same record.
- **Rare objects.** Cells next to reachable ground with a look the area almost never repeats (the starter Poké Balls on the table) are listed as "odd ones out" and offered first.
- **Recognition.** A new sprite is matched to known records by pixel share, plus a bonus for being seen in the same area or cell before. The answer is worded as sure, probably, maybe or unknown.
- **Text** (`player/letters.py`). Each 8×8 glyph hash maps to a character, learned by voting the model's readings against the frame. After a few lines, text is read with no model call.
- **Readouts** (`player/watch.py`). HP bars, numbers, names and menu rows are named by the model once per layout, then read by code every frame.
- **Refusals.** When the game walks the player back (Oak's "Don't go away yet!"), `act.put_back` compares the screen before and after and marks the option as refused.

## How the model is called

There is no tool calling. Every call goes through `agent/model.py` `ask()`: a system prompt, a text packet, optional images and a JSON schema that constrains the reply. Every call is logged to `calls.jsonl` with its role.

| role | when | asks |
|---|---|---|
| `decide` | every decision (not during a standing order) | pick one option number |
| teacher (`player/teacher.py`) | a new glyph, layout, area or person | read this text, fill these blanks, name this layout, caption this picture |
| reviewer (`player/review.py`) | a dialogue closes with text not read before | which quoted lines are instructions |
| quest (`player/quest.py`, behind a flag) | an event: new text, arrival, refusal, stuck | what does the game want next; has each quest happened |

Code checks every answer: a quote must appear in the real text, a number must be a real option, a guess is stored as a guess.

## Where it stands (2026-11)

- **Works**: from a fresh boot it can leave the bedroom, reach Oak's lab and pick a starter; the bench passes 7 of 10 scenario runs. The live "put-back" check (the game refusing a walk) passes 4/4.
- **Doesn't yet**: the agent forgets what it is doing between scenes. The current experiment (Q1–Q4) is a **quest log** written from what the game says.
  - Q4 result: replies are always valid JSON, junk quests 1, false closes 0. But it notices only 54% of new requests (gate 80%), and it never notices a quest is done (0/12).
  - Next: find a way to ask "is this done?" that the small model can answer, or let code decide it.

## Layout

| folder | what |
|---|---|
| `player/` | the agent: see, decide, act, remember (`player/run.py` is the loop) |
| `agent/` | emulator wrapper (PyBoy), model client, odometer |
| `bench/` | saved game states with pass/fail checks, for repeatable tests |
| `scripts/` | runner, live viewer, experiment and check scripts |
| `docs/` | spec, testing rules, plans and reports |

## Run

Put the ROM in `Rom/` (or set `POKERED_ROM`). Runs are saved to `runs/`.

```powershell
python scripts/run_agent.py --boot --run my_run --decisions 50
python scripts/watch_run.py   # live viewer at http://127.0.0.1:8765
```

## Test

```powershell
python -m pytest -q
```

Rules in [docs/testing.md](docs/testing.md).
