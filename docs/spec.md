# Second Hand spec (v0.4, 2026-12-10)

This describes the system as it is built today. It replaces v0.3 (2026-10-10, Perceiver / Chooser / Orchestrator), which was never built in that form; see git history.

## 1. Goal

A harness that lets a multimodal model play a video game from the screen alone, with no training on that game.

- **First game:** Pokémon Red in PyBoy (you supply the ROM). It also plays any game shown in a desktop window on Windows.
- **Measure of success:** progress through the game, judged from RAM truth that the agent never sees (§9).

## 2. Principles

1. **One brain.** A single model call per decision. It sees the plain screen and a measured text state, and replies with a short list of actions. No planner, orchestrator or option menu.
2. **Code measures, the model judges.** Code reports only what it measured: position, map, walls, exits, text read, what each action did. The model decides what it means and what to do next. Code never marks a goal done.
3. **Nothing becomes a fact without evidence.** An exit exists because the player crossed it. A wall exists because a press bumped. A name comes from game text or the model's own `place_name`. Model guesses are stored as guesses.
4. **Ask a model once, then recognise in code.** A new glyph, screen layout or readout is named by one teacher call (§6). After that, code reads it with no model.
5. **Generic core.** No game tables and no RAM reads in `player/` or `agent/`. The only game-specific text is the optional `--game` brief (`player/decide.py:GAME_BRIEF`).
6. **RAM is for scoring only.** `scripts/run_agent.py` and `player/corpus.py` read it. The agent never does.

## 3. Layout

| Path | Role |
|---|---|
| `player/run.py` | The runner: the decision loop, CLI, run folder, GPU guard |
| `player/decide.py` | The one decision call: system prompt, JSON schema, reply validation (`act_list`) |
| `player/card.py` | The state text the model reads (`state`), screen kind, menu rows, argument checks |
| `player/act.py` | Carries out actions (`run_actions`, `carry_out`), reflexes, wakes |
| `player/senses.py` | Frame to view: 16 px cells, looks, glyphs, layout (open / boxed) |
| `player/map.py` | Spatial memory: areas, position, edges, exits, routes, the ASCII map |
| `player/records.py` | Linked memory: people, places and objects, with counted links |
| `player/journal.py`, `notes.py` | The action journal; the model's own notes (`remember` / `recall`) |
| `player/letters.py` | Glyph hash to character table, learned from teacher reads |
| `player/watch.py` | Readouts (bars, numbers, menu rows) named once per layout, then read in code |
| `player/looks.py`, `eyes.py` | What each tile look did when walked; a small learned walkable-chance net (torch) |
| `player/teacher.py` | One-question model calls: read text, fill a blank, label a layout |
| `player/corpus.py` | Offline replay of recorded runs (scoring only, reads RAM) |
| `agent/env_pyboy.py`, `env_window.py` | Game environments: PyBoy (in-process, or out-of-process for `--live`) and a desktop window |
| `agent/model.py` | Model clients: Ollama plus OpenAI-compatible hosted providers, reply cache, `calls.jsonl` |
| `agent/observer.py`, `track.py` | Settle detection, frame shift, odometer |
| `bench/executor.py` | Tile walker: screen cell to D-pad presses, learning walls by bumping |
| `scripts/run_agent.py` | `player.run` plus RAM truth per decision and a savestate every 5 decisions |
| `scripts/watch_run.py` | Read-only live viewer (http://127.0.0.1:8765) |
| `scripts/truth_pokered.py` | Pokémon Red RAM reader (evaluator only) |

## 4. Environment contract

The agent talks to a game through one object with four methods: `screenshot()`, `press(key, frames)`, `tick()` and `listen(fn)`. `WindowEnv` adds `watch(fn)`, because a window keeps playing between presses.

- **Buttons:** `UP DOWN LEFT RIGHT A B START SELECT`.
- **Frame:** 160 x 144 RGB. A window is captured from its client area and scaled with nearest-neighbour; `--crop` cuts borders.
- **Implementations:** `PyBoyEnv` (headless), `ProcessPyBoyHost` (`--live`: real-time emulator in its own process, streamed to the viewer) and `WindowEnv` (Windows; keys are posted to the window, or sent as a real keyboard with `--input focus`).
- **Screen-reading assumption:** a top-down, tile-based Game Boy screen with the player in the centre cell. Other layouts need work in `player/senses.py`.
- **Boot:** `--boot` presses START and A until the first boxed screen (`run._boot`).

## 5. The decision loop (`player/run.py:play`)

Each decision `n`:

1. **Observe.** Wait for a settled frame and cut it into cells. Update the map (position, new cells, cuts between places) and the tracked sprites.
2. **Read.** On the first sight of a screen layout, name it and its readouts (`watch.see`). Advance a text box that offers no choice (`act.settle_text`), and read the text with the letter table.
3. **Remember.** Update the linked records (`records.see`). Credit the previous decision's last action with what its outcome screen showed: new areas, new text, changed readouts, names, links (`_new`), and new ground cells (`_cells`).
4. **State.** `card.state(s)` builds the text the model reads (§7). The frame is saved to `frames/NNNNNN.png`.
5. **Decide.** `decide.act_list` sends the system prompt, the state and the screen scaled 3x. The reply is `{note, actions[1..5], remember?, goal?, place_name?}`. A malformed reply gets one retry that names the problem. Three decisions in a row with no valid reply end the run.
6. **Act.** `act.run_actions` runs the list in order and journals each action as it runs. The list stops at the first wake that changes the situation: a wake not in `ON_LIST`, or a change of area or screen kind. An action that cannot run (off the map, no such row, wrong screen) is skipped unpressed, along with the rest of the list. Its reason goes on the journal line the next state shows.
7. **Learn.** Store the name typed at name entry, or the one the game says ("So your name is RED!"), in `memory/self.json`. Teach unknown glyphs with one teacher call. Write `remember` to the notes, `goal` to the actor's own goal, and `place_name` to the area label.
8. **Write.** Append the decision to `trace.jsonl` and `presses.jsonl`, the game's texts to `memory/texts.jsonl`, and the notebook. Save the map and records. Every 300 new walk labels, retrain the eyes net.

### Actions (the model's whole vocabulary)

| Action | Effect |
|---|---|
| `press keys` | 1–6 raw buttons, in order |
| `walk_to mark` or `walk_to x y` | Walk over known floor to a marked map cell; a way-out letter walks through it |
| `go place` | Walk over known exits to another known place |
| `step dir n` | Walk straight 1–9 steps; stops at a wall, text or cut |
| `use dir` | Face `dir` and press A (talk, read, check) |
| `explore` | Walk to the nearest untried edge of this place and press out of it (moves only, never A) |
| `pick row` | Pick the menu row with that text (menus only) |
| `type text` | Type a name on a name-entry screen and confirm |
| `recall query` | Search notes, game text and known names; presses nothing and ends the list |

World actions (`walk_to step use explore go`) run only on a world screen. `pick` and `type` never run there.

## 6. Model calls

| Role | When | Module |
|---|---|---|
| `decide` | Once per decision, plus at most one retry | `decide.act_list` |
| `label_layout` | The first sight of a screen layout, then per batch of new readout candidates (capped per layout) | `watch.see`, `teacher.label_layout` |
| `read_text` / `fill_blank` | Only for glyphs the letter table does not know; the same glyph set is not asked twice | `run._teach`, `teacher` |

Every call is logged to `calls.jsonl`, with prompt and output tokens. Replies are cached, so a repeated identical request costs nothing.

**Models.** The default is local Ollama `gemma4:e4b-it-q4_K_M`. Hosted models use `--model <provider>/<model>`: openai, anthropic, gemini, deepseek, openrouter, groq, or any OpenAI-compatible server (`compat/<model>`). Keys come from `.env`; adding a provider is one entry in `agent/model.py:PROVIDERS`.

**GPU guard.** A local model refuses to start if more than 2048 MB of GPU memory is already in use. Our own warm Ollama model is not counted. Hosted models skip the guard.

## 7. The state text (`card.state`)

Capped at 9,000 characters (about 3,500 tokens). The map is never cut. In order:

- **Screen:** what kind of screen this is and how it works, from measured signs only (`card.screen_line`). Information for the model, never a gate: the action vocabulary and its checks are the same on every screen.
  - *a place you walk in:* a direction press moved or cut in this area, or the player walked in through a door.
  - *an open screen not yet walked:* no box, and no direction press has tested it yet. The map is still shown.
  - *a still full screen:* 3 or more direction presses here, all bumped, none moved (a title, a cut-scene, a picture). The map is left out.
  - *a name-entry grid* (`keyboard`: 3 or more rows of single letters): a field to type into, not rows to choose. It gives the grid's controls and points at `type`, and its rows are headed "Grid rows (letters, not choices)".
  - *a menu / a battle menu:* the cursor row, `pick` named first (it moves the cursor to a row by its text and chooses it), then the hand controls (arrows move, A chooses the row under it, B goes back, SELECT does not choose). Replayed battle prompts where gemma4 pressed A on GROWL while meaning SCRATCH: with `pick` named it used `pick` 12 of 12 times and chose SCRATCH by name, against 12 of 12 bare A presses without. A battle needs the teacher's `battle` label **and** its measured sign, two health bars drawn alike (`Watchers.pair`, `s.battle`). The same flag drives battle column grouping and the status line.
  - *a picture a menu opened*, *a text box.*
- **Where:** the place by its label or measured description, and its visit count.
- **Status:** readouts named by the watchers (health bars, numbers).
- **Goal:** the actor's own goal if it set one, else the run's `--goal`.
- **Said:** the game's last 8 texts.
- **Screen:** on a world screen, the ASCII map around the player (`@`): floor, walls, untested cells, numbered marks (`+` unusual cells, `*` unchecked things, `p o s d t` confirmed kinds, exit letters), unexplored edges, outward presses tried, and known places with their links. On a menu, the rows and the cursor.
- **Last actions:** journal lines, each with what it measurably got ("bumped", "no change", "new text", "area a2").
- **Plan and repeats:** the last note, and the repeats code can see (the same action, the same place, nothing new).
- **Notes:** the model's `remember` facts for this place and for what is on screen, plus `recall` hits.

## 8. Memory (run folder)

Each run writes to `runs/<NAME>/` (or `$AVATAR_RUNS/<NAME>/`). Running again into the same folder resumes from its memory.

| File | Contents |
|---|---|
| `trace.jsonl` | One row per decision: step, screen, place, tile, frame, choice, actions with wakes, outcome, calls, ms |
| `presses.jsonl` | The buttons pressed per decision |
| `calls.jsonl` | Every model call |
| `frames/` | The settled frame each decision saw |
| `memory/journal.jsonl` | Every action with its wake, effects and what it gave |
| `memory/` (map, records, `notes.jsonl`, `texts.jsonl`, `self.json`, `notebook.json`) | Map, linked records, the model's notes, game text, player name, viewer notebook |
| `looks.jsonl`, `letters.jsonl` | Per-run tile looks and letter table, seeded from `runs/looks`, `runs/letters` and `runs/eyes` (`seed_stores`) |
| `truth.jsonl`, `checkpoint/` | `scripts/run_agent.py` only: RAM truth per decision, savestate every 5 decisions |

## 9. Evaluation

RAM truth (`truth.jsonl`, from `scripts/run_agent.py`) is the yardstick. Pokémon Red milestones, each holding at the first truth row with:

| Rung | Condition |
|---|---|
| M0 | Left the bedroom (map 37), left the house (map 0), reached Oak's lab (map 40) |
| **M1** | Starter Pokémon: `party > 0` |
| — | First battle ended; reached Route 1 (map 12) |
| **M2** | Route 1 `y <= 12`, or Viridian City (map 1) |
| **M3** | Viridian Mart (map 42), then Oak's lab again |

There is no scorer script in the repo now; `scripts/ladder.py` and `score_runs.py` were removed. Read `truth.jsonl` directly.

## 10. Tests

`python -m pytest` runs the suite: 353 pass, and 4 skip when local run data or a checkpoint is missing. It is hermetic (no network, model or ROM), runs in parallel by default (`-n auto`) and takes about 20 s. The rules are in [testing.md](testing.md). CI runs it on every PR after `pip install -e ".[dev]"`.

## 11. Status (2026-12-10)

### Live check

One run from power-on: `scripts/run_agent.py --boot --run spec_check_1210 --decisions 30 --game "Pokemon Red"`, local gemma4 e4b. It made **no progress**: RAM shows map 0, x 0, y 0 for all 30 decisions, and the game was never started.

- **Decisions 1–13, the NEW GAME / OPTION menu.** The state listed `"NEW GAME" (cursor)`. The model pressed SELECT 11 times, reading "select NEW GAME" as the SELECT button, and never used `pick` or A. At decision 13 it pressed B, which went back to the title screen.
- **Decisions 14–30, the title screen.** The title screen has no box, so `card.kind` called it a world screen. The map drew it as place `a2`, with `+` marks on the logo. The model "explored" it with `explore` and single steps. Every wake was `unknown`, and nothing on the state said the screen was not a place.
- **Cost:** 31 model calls (30 `decide`, 1 `label_layout`), 30.5 s of model time in total, about 1,560 prompt tokens per decision.

This is a single short run (n = 1) on the smallest model. It shows two failures in the current contract:

1. **A boxed menu offers no clear way to confirm.** A small model takes "select" literally. Possible fixes: the state names the confirm (`pick "NEW GAME"`, or A on the cursor row) on menu screens, or press SELECT never confirms a menu.
2. **Any screen without a box is treated as a world.** A title screen, a cut-scene or a full-screen image gets mapped and walked. It needs a measured test, such as "no press moved the view", before a screen counts as a world.

### After the Screen line (same command, run `screen_line_1210`)

- **Decision 1:** the state said `Screen: a menu. The cursor ▶ is on "NEW GAME" ...`, and the model pressed A. The game started.
- **Through decision 16:** it got through the intro and naming, left the bedroom and the house, and reached Oak's lab (map 40). That is M0, against no progress before.
- **No starter in 30 decisions:** decisions 21–28 in the lab were mostly SELECT and A presses on the world screen.
- **Cost:** 52 calls, 38 s of model time.
- **Fixed after this run:** the naming screen had been called "a battle menu", because one teacher guess drove battle grouping, which also split "NEW NAME" into two rows. Every new room had also said "not yet known to be a place". Both fixes were confirmed by the next run.

### Confirming run (`screen_line2_1210`, after raising the GPU guard)

- **Naming** read as `Screen: a menu`, not a battle menu. Rooms read as `a place` once walked into.
- **Oak's lab (map 40) by decision 12**, against 16 before.
- **No starter in 30 decisions:** during Oak's talk the model pressed A for decisions 15–19, then explored the lab for decisions 20–30 looking for an exit.
- **Cost:** 51 calls.

### Pop-up fixes (run `popup_fix_1210`)

- **A walk now stops when a press opens a box or menu.** Before, it kept pressing the direction into the box, and after three presses that changed nothing it reported "nothing moved".
- **A repeated text now shows in the result line** as `the same text again: '...'`, instead of "nothing new" or "nothing moved".
- **Live:** Oak's warning was again reached at decision 25, and each later explore stopped after one DOWN. The model was told the warning came again (decisions 26–30) but kept exploring for an exit. Oak's lab by decision 17, no starter.
- **Still open:** when the game walks the player back itself, the map doesn't track it.

### Game reactions, game-made moves, next to you (run `reactions2_1210`)

- **The result line now reports the game's reactions** in a `Game:` part, whether or not they are new. It lists texts said (and said again, with a count), moves the game made, and a menu, picture or text box left open. Example: `#28 explore. Got: nothing new. Game: said again 'OAK: Hey! Don't go away yet!' (3rd time); walked you back to (5,7), where you started.` Progress counting ("nothing new") is unchanged and separate. The trace records it per action as `game`.
- **Moves the game makes are tracked:** after a text, `Map.relocate` matches the screen against the place's stored cells and moves the player to where it fits best. It does this only when that fits better than the odometer's position. Standing on two cells of a place now counts as having walked there, so the Screen line no longer calls it "not yet a place".
- **`Next to you:` on the map** names the marks on the four touching cells and how to reach them: `use` for a thing, a step for a way out.
- **Live:** the lab sequence was reported correctly (decisions 26–29). The first Poké Ball was named next to the player at decisions 23 and 26. The model still chose to explore for an exit, so no starter. The state now carries the facts it needs; the decision is the model's.

### deepseek-flash, and both models from Oak's question

- **From boot (`ds_reactions2_1210`, 30 decisions):** deepseek-flash talked to people, read signs and walked the town, but never went north into the grass that sets off Oak's scene. No lab, no starter. 48 calls, 80k prompt tokens. The key has to be loaded from `.env` into the shell first (see the README); the code does not read `.env`.
- **From the lab checkpoint** (`runs/reactions2_1210/checkpoint/000025`, right after Oak's question, fresh memory, 15 decisions):
  - **deepseek-flash:** walked to the middle ball and took Squirtle at decision 2, declined a nickname, and was in the rival battle by decision 8.
  - **gemma4 e4b:** `use RIGHT` on the ball named in `Next to you` took Charmander at decision 2. Then it spent decisions 4–10 on the nickname grid (the name came out garbled) and was in the rival battle by decision 13.
  - **So the same state that gave "explore for an exit" in the full run gives the starter when memory starts fresh.** The difference is the run's history: about 20 decisions of "find a way out" in the journal and the plan.

### Old plans and the name grid (offline replays)

The saved prompts were replayed through each model with one change at a time (3 tries per prompt).

- **Old plans:** on the three lab prompts where gemma4 kept exploring, cutting the old plan or the action history changed almost nothing. Explore fell from 9 of 9 only to 8, 9 or 6.
  - Writing the goal in for it and naming the balls still left it exploring 7 of 9 times.
  - Only the goal written in plus no exploration framing stopped it exploring, and then it walked to a mat or door instead.
  - deepseek-flash on the same prompts never explored.
  - **Conclusion:** the pull is gemma4's habit of defaulting to `explore`, not stale history. Use a stronger model for progress runs.
- **Name grid:** the menu wording ("A chooses the row") made gemma4 `pick` letter rows, typing one letter per pick. The grid wording above made it `type` the name 6 of 6 times, against 0 of 6 before.
- **Fixed: the player's name.** A typed field now counts only on a grid that was already open, so the rows a grid changes as it opens (its prompt) are not a field. And only a run started from power-on (`play(boot=True)`) takes the first typed field as the player's name; a run started mid-game learns the name only from the game's words.
- **Fixed: `type` typed the letters under the cursor, not the name.** It pressed A three times wherever the cursor was, so `type "RED"` gave "AAA". `type_name` now walks the cursor to each letter with the arrows (`to_char`, reading the grid after each press), presses A on it, then confirms as before.
- **Live (`gemma_lab3_1210`, gemma4, 15 decisions from the lab checkpoint):** took Charmander at decision 2, typed the nickname RED at decision 5 (the battle text reads "RED used SCRATCH!"), and reached the rival battle. The player stayed unnamed ("You are the player."), as it should from a saved state.

### Battle feedback (runs `gemma_lab3_1210` → `gemma_lab5_1211`)

- **Cause of the toggling:** in a fight, a working attack was reported as "nothing new". The end screen is a menu, and menu screens counted nothing; repeated battle lines are near texts already heard. The prompt's "nothing new 3 times, try another way" then moved the model off SCRATCH. A DOWN on the battle menu was reported as "Bumped a wall".
- **Fix 1:** when `s.battle` is measured, a bar shown on both screens that changed value counts as progress (`_moved` in `player/run.py`), even back to a value seen before. A bar that only appears or disappears (a move menu covering it) does not. Outside a fight the old rule stands.
- **Fix 2:** an action that ends on a menu reports the menu, not the map: `cursor moved from "SCRATCH" to "GROWL"`, `cursor still on "GROWL"`, or `the menu now shows "FIGHT" / "ITEM", cursor on "FIGHT"` (`_cursor_words` in `player/act.py`).
- **Live:** before the fixes the model swapped between SCRATCH, GROWL and DOWN and never hit again after the first SCRATCH. After them it chose SCRATCH every turn, from decision 9 to 15 (enemy 20 → 3 HP), but lost the fight on HP. After the battle it explored the town for 10 decisions without a goal.

### Known issues

- **`torch` is a runtime dependency but not in `pyproject.toml`.** `player/eyes.py` imports it as soon as seeded weights exist (`runs/eyes/walkable.pt`), so an install with only `pip install -e .` crashes at its first decision. `requirements.txt` lists it, and the README installs both files. CI misses it because no test loads the weights.
- **The GPU guard limit was raised from 1536 to 2048 MB.** On the dev machine, Steam, Discord and other apps alone held 1530–1600 MB, which refused local runs at the old limit.
- **The README's "How it works" is out of date.** It still describes the numbered-options loop ("Offer"), open leads and a `--free` flag. All three were removed with the one-brain actor.
- **Earlier single-brain results are thin too:** starter in 1 of 3 runs (the first rival battle was reached), and town navigation slower than the old option path. Open items from then: a gate that skips actions that bumped before, and stepping through doors.

## 12. Open questions

- **Generality:** Pokémon Red is in every model's training data. A second, unfamiliar game is the real test of the generic core.
- **Small local model vs hosted:** can gemma4 e4b reach M1 reliably under the one-brain contract, or does the contract need a stronger model?
- **Memory use:** which parts of the state text does the model actually act on? Nothing measures this yet.

## Map from the scroll tracker, and fresh boots

- The map now follows the scroll tracker even when the player presses nothing. When the screen scrolls after a door's blank (Oak's escort), or between presses (a scripted walk), the map moves the player there. It marks the cells walked and counts them in the area's `carried` (saved in map.json).
- An area the game walked the player through is called a place you walk in: "the game walked you here; the screen scrolled with you". Before, a room entered by escort said "not yet known to be a place you walk in", with no map, and the actor only talked to Oak (`gemma_boot_1211`, decisions 23–30).
- `--boot` deletes the run's folder first, so a fresh game never loads an earlier run's journal, map, notes or name. The shared terrain labels (floor/wall per look) are copied in, read-only.

## Exploration ledger (places and leads)

Diagnosis (gemma_boot2_1211): the agent saw only the current room in detail. Places was a bare link list, so it could not tell that the town still had an open north edge while it was indoors. `explore` took the nearest untried edge of the current room, or the room's rim (its door first) when none was left, so it walked out of each finished room and bounced between rooms. Measured on that run's final map: town 37 untried edges, lab 21, both house rooms 0.

- **What is left in each place** (`Map.leads`, `card.left`): every Places line ends with "Left to try: north 14 edges, east 18 edges, …, 5 things not checked; about 13 steps away." or "Nothing untried left here." Edges are untried presses by the side they face. Things are the cells the map marks `*` that no A press has reached. All of it is measured from the map; nothing is named for the model.
- **Explore across places** (`Act.explore`): with no place given, this place's untried edges first. When none are left, it travels (`Map.trip`) to the nearest place that has some and explores there. The rim and its door are only the fallback when no place has anything left. `{"do":"explore","place":"a4","side":"north"}` goes there and tries only that side.
- **Working on** (`s.lead`, `card.working`): the lead explore last worked on is shown as "Working on: exploring a4 north since decision 13; 12 edges left there." until it is done, then "Finished: …" once.
- Offline bench (gemma4, 4 wander prompts in the house × 3): the ledger text alone changed nothing (0 of 12 left for the town in either variant; explore 3 of 12 in both). The change in behaviour has to come from explore itself.

Fixes found by the ledger boot runs (gemma4, 40 decisions each):
- **The door you came out of is not untried** (`untried` skips `way_in`): explore went out of the house, took the door's own edge as the town's first untried edge and walked straight back in (`gemma_ledger_1211`, decision 28).
- **What is left to try never lies through a door** (`Map.reach`, used by `untried`, `ways`, `rim`): the town's top untried edge was behind the house door, so explore walked through it (`gemma_ledger2_1211`).
- **A walk stopped by a text and walked back is a turned-back edge** (`go` sets `tried`; `turned` counts a text read again). Oak's "Don't go away yet" fired on the way to the lab's south edges 12 times, and the edges stayed untried (`gemma_ledger3_1211`).
- **explore says why it did nothing**, on the journal line: "no untried edges left in a6; 3 things not checked there (*6 *7 *9: walk_to and use); places with untried edges: …".
- `okey` keys an explore lead by place and side (a refused explore crashed the run).

| Run | Reached town's north edge (Oak's stop) | Lab | Starter |
|---|---|---|---|
| gemma_boot2_1211 (before the ledger) | never in 30 | never | no |
| gemma_ledger_1211, gemma_ledger2_1211 | never in 40 | never | no |
| gemma_ledger3_1211 | 18 | 19 | no (stalled on Oak's turn-back) |
| gemma_ledger4_1211 | 21 | 22 | no (explored past the balls 8 times) |
| gemma_ledger5_1211 | 13 | 14 | no (walked beside the balls, never pressed A; the balls then left the map) |

## Repeats, progress and orientation

- **Seen before** (`player/history.py`, `History`): each decision starts from a fingerprint: on a place the area, cell and facing; on a menu the layout and the row under the cursor; else the screen kind and the last text. When the current fingerprint was seen in the last 12 decisions, the state says so: "Seen before: you were in this same state (a5 (5,4) facing RIGHT) at decisions 10, 12, 14, and nothing new came of it. What you did from here: use RIGHT x3." When the last 2p+1 states repeat with period 2–4 and nothing new came of them: "You are going round a loop of 2 states …".
- **Progress tally** (`history.progress`): "Progress in the last 10 decisions: 0 new places, 1 new text, 0 other changes, 79 cells explored. Last new thing: decision 25 (text '…')." It replaces "Your last N actions gave nothing new".
- **Player facing follows the game's own moves** (`Map._carry`): a straight walk the game made (Oak walking the player back) sets the facing. Checked offline against RAM on 20 saved states: the map's facing was wrong 6 times, all after such a walk back.
- **Other characters' heading** (`Map.heading`): a tracked sprite that moves one cell keeps that direction, shown as "person at (3,3) mark p1, last moved LEFT". Offline against RAM, a sprite faced the way it last moved 30 of 33 times. Reading facing from a sprite's pixels was not reliable: exact looks do not carry across maps, and tolerant matching reached only 0.6–0.7.
- **A bumped odd cell stays a `*`**: the starter balls are odd cells. Once the agent walked into one, the map drew it as a wall and the agent lost the balls (`gemma_hist_1211`).
- First fresh boot to the starter (`gemma_orient_1211`, gemma4, 40 decisions): Oak's stop at 13, lab at 14, starter at 23 after "Seen before: … at decisions 20, 21 … explore x2" (the model switched from explore to `use RIGHT` on the ball). Nickname RED, rival battle won at 39 (SCRATCH by pick), out of the lab at 40.

## Steering

The user can give the agent instructions it must follow: `--steer "..."` at start (repeatable), and lines in `runs/NAME/steer.txt`, which `run.steering` reads again before every decision, so a running agent can be steered. The state shows them at the top, before the goal: "Your user's instructions (follow them; they come before your goal and plans): - …". The system prompt says to follow them ahead of the agent's own goal and plans. Nothing in code enforces them; they are instructions, not gates. Example: `--steer "Do not nickname your Pokémon."`. A line that first shows after the run started is marked "(new: added at decision N)" for 5 decisions. The live viewer has a text field that appends a line to the shown run's `steer.txt`.

A briefing for the whole run goes in a text file: `--instructions FILE` copies it to `runs/NAME/instruction.txt`, read once at start (a resumed run keeps it). It is put in the system prompt after the game notes, under "Your user's briefing for this run …", so it is the same on every call. It can say what you want, give facts, and say what each control does, which comes before the game notes. Example: `docs/instruction.example.txt`.

Keep instructions plain: "when the game offers one, answer NO" made gemma4 press SELECT six times hunting for a nickname prompt and decline the starter itself (`gemma_steer_1211`); offline, the plain wording picked YES on the starter 3 of 3 and never pressed SELECT.

## Press record (learned passively)

Every press goes through `act._Act.press`, which classifies what it did from the screen before and after it: moved, bumped or changed place on a world screen; opened, typed, moved the cursor, closed, changed screen or nothing on a menu; showed a text or nothing on a text box. A menu is named by its whole screen text with the cursor hidden and digits dropped (`player/menus.py`), so a cursor move is not a new menu. An A on a menu row and a B on a menu record their outcome (`opened m2`, `back to m1`, ...). It is all logged to `runs/NAME/menus.jsonl` and kept on `Sensed.menus`; the state does not show it. A menu map in the state was tried and dropped: it pulled gemma4 off FIGHT into ITEM and RUN mid-battle (1 of 3 rival battles ended in 15 decisions, against 3 of 3); replayed without it, FIGHT 12 of 12. An `explore` for menus was built too and never called in 6 runs, so it was dropped.

## Log analysis: what the agent uses (7 gemma4 boot runs, 40 decisions each)

- **Verbs:** about one action per decision. `explore` is the main verb (12–21 per run), with a place in about half of them. No run ever used a side, `go` or `recall`. `pick` handles every menu.
- **What gave something new** (journal "Got: new"): explore 15–47% (rising over the ledger fixes), pick about half. `use`, `step` and `walk_to` almost never did (0–11%), except in the starter run.
- **State lines** (gemma_hist_1211, gemma_orient_1211): the progress tally showed in 37 of 40 prompts each, "Seen before" in 16 and 11. After a "Seen before", the model switched to an action not listed in it 9 of 16 and 7 of 11 times. The loop line never fired. "Working on" showed in 10–11 prompts, always naming a listed place. "last moved" showed 3 times.
- **Checks:** facing agreed with the last walk in every world prompt (the one apparent miss was a name-grid cursor press). "[you are here]" always matched the Where line. The progress window counted 9 decisions, not 10 (fixed). The state text runs about 3.5k characters (median), peaking at 5.9k.
