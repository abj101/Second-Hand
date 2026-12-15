# Second Hand spec (v0.6, 2026-12-14)

This describes the system as it is built today, its progress (§11), how well its state works (§12) and what is still missing (§13). Earlier designs are in git history.

## 0. Start here

**Where it is (2026-12-14).** From power-on, gemma4 e4b (local) takes the starter at about decision 22 and reaches Viridian City (M2) at 33–102. It takes Oak's Parcel in almost every run, and delivered it (M3) from boot once, in `vb26_1` at decision 129. Three more deliveries came from runs resumed at a checkpoint. No run has a badge. Finishing the game is far off: M3 is about the first hour of play.

**Run, score, resume.** These are the flags the `vb*` evaluation runs used:

```bash
python scripts/run_agent.py --boot --run NAME --decisions 200 --game "Pokemon Red" --intents   # scored run from power-on (needs Rom/ and Ollama gemma4:e4b-it-q4_K_M)
python scripts/run_agent.py --from runs/NAME/checkpoint/000110 --run NAME_r1 --decisions 150 --game "Pokemon Red" --intents   # carry on from decision 110, memory and all
python scripts/score_run.py NAME [NAME ...]   # milestones (RAM truth), then what the decisions went to (§9)
python -m pytest                              # hermetic suite, about 10 s
```

`--game` names the shared stores (`runs/things/`, `runs/menus/`): "Pokemon Red" uses `pokemon_red.json`, the current one. "Pokémon Red" spells a different, older store, `pok_mon_red.json`.

**Where the evidence is.**
- **Per run:** `runs/NAME/`. `trace.jsonl` has one row per decision, `calls.jsonl` every prompt and reply, `truth.jsonl` the RAM truth, and `memory/intents.log.jsonl` each reminder event (§8).
- **Offline replays of logged prompts:** `plans/exp/` in the private experiments repo. E10 and E11 are cited below.
- **What blocks progress now:** §13, each gap with its run and decision numbers. Read it before choosing what to build.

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
| `player/senses.py` | Frame to view: 16 px cells, looks, glyphs, layout (open / boxed; a box needs blank paper inside) |
| `player/map.py` | Spatial memory: areas, position, edges, exits, routes, the ASCII map |
| `player/records.py` | Linked memory: people, places and objects, with counted links |
| `player/journal.py` | The action journal |
| `player/history.py` | Repeats and progress: the state each decision started from, and what came of it |
| `player/menus.py` | The press record and learned menu paths: what each press did (logged), and which row leads to which menu (used by code, never listed) |
| `player/letters.py` | Glyph hash to character table, learned from teacher reads |
| `player/watch.py` | Readouts (bars, numbers, menu rows) named once per layout, then read in code |
| `player/looks.py`, `eyes.py` | What each tile look did when walked; a small learned walkable-chance net (torch) |
| `player/teacher.py` | One-question model calls: read text, fill a blank, label a layout, name a thing, list the names in a text |
| `player/things.py` | What each thing turned out to be: the model's guess at its kind and what pressing A at it did, shared between runs |
| `player/signs.py` | Names from signs: what a sign names, and which part of a place each name covers |
| `player/keep.py` | The `keep` call: one conversation line in; an errand for later, a note about a place, or nothing out |
| `player/intents.py` | Reminders (`--intents`): errands from `keep`, made due by code (arrive at a place, somebody in sight, low health), shown in place of the goal line, closed by the model's answer or a measured `until` |
| `player/corpus.py` | Offline replay of recorded runs (scoring only, reads RAM) |
| `agent/env_pyboy.py`, `env_window.py` | Game environments: PyBoy (in-process, or out-of-process for `--live`) and a desktop window |
| `agent/model.py` | Model clients: Ollama plus OpenAI-compatible hosted providers, reply cache, `calls.jsonl` |
| `agent/observer.py`, `track.py` | Settle detection, frame shift, odometer |
| `bench/executor.py` | Tile walker: screen cell to D-pad presses, learning walls by bumping |
| `scripts/run_agent.py` | `player.run` plus RAM truth per decision and a savestate every 5 decisions |
| `scripts/watch_run.py` | Live viewer (http://127.0.0.1:8765), with a steer box that writes to the run's `steer.txt` |
| `scripts/truth_pokered.py` | Pokémon Red RAM reader (evaluator only) |
| `scripts/score_run.py` | Milestone table per run, from `truth.jsonl`, and a behaviour table from the run's own logs (§9) |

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
5. **Decide.** `decide.act_list` sends the system prompt, the state and the screen scaled 3x. The reply is `{note, actions[1..5], goal?, place_name?}`. A malformed reply gets one retry that names the problem. Three decisions in a row with no valid reply end the run.
6. **Act.** `act.run_actions` runs the list in order and journals each action as it runs. The list stops at the first wake that changes the situation: a wake not in `ON_LIST`, or a change of area or screen kind. An action that cannot run (off the map, no such row, wrong screen) is skipped unpressed, along with the rest of the list. Its reason goes on the journal line the next state shows.
7. **Learn.** Store the name typed at name entry, or the one the game says ("So your name is RED!"), in `memory/self.json`. Teach unknown glyphs with one teacher call. Write `goal` to the actor's own goal, and `place_name` to the area label. Both fields are optional, and gemma4 fills neither: 0 of 1,480 decide replies in `long_13`, `vb20_1`..`vb24_1`, `vb25_r1` and `vb26_1` (§13). With `--intents`, each new conversation line goes to one `keep` call. An errand it returns becomes a reminder. The reply's `reminder` answer about a due reminder is handled here too: "carried out" closes it.
8. **Write.** Append the decision to `trace.jsonl` and `presses.jsonl`, the game's texts to `memory/texts.jsonl`, and the notebook. Save the map and records. Every 300 new walk labels, retrain the eyes net.

### Actions (named, per screen)

The model is offered what it can do on this screen, not buttons. The prompt lists only the actions the screen offers (`decide.OFFER`, one line each), and the reply schema accepts only those, each with exactly its own arguments. (With one shared argument list the model left out `step`'s count, and a run stopped on invalid replies after 7 decisions.)

| Screen | Actions offered |
|---|---|
| world | `walk_to`, `step`, `use`, `check`, `explore`, `confirm`, `back`, `open_menu` |
| menu | `pick`, `scroll`, `back`, `swap` |
| name-entry grid | `type`, `back` |
| text box | `confirm`, `back` |
| picture | `confirm`, `back` |

Code owns which button does each named action (`decide.CONTROL`): `confirm` is A, `back` is B, `open_menu` is START, `swap` is SELECT.

| Action | Effect |
|---|---|
| `walk_to mark` or `walk_to x y` | Walk over known floor to a marked map cell; a way-out letter walks through it |
| `step dir n` | Walk straight 1–9 steps; stops at a wall, text or cut |
| `use dir` | Face `dir` and talk, read or take what is there (walk next to it first) |
| `explore [place] [side]` | Walk to the nearest untried edge of this place (or go to the named place and do it there; a name from a sign works too; with a side, only that side) and press out of it. On the way it checks, once, each thing on screen it does not know yet (`_Act.passing`): signs, people, items. A choice, a battle or a new place ends it |
| `check <mark>` | Go beside a marked thing (one that walks is followed step by step, 5 tries), face it and press A once: talk, read or take |
| `pick row` | Move the cursor to the menu row with that text and choose it. If the row is on another menu, code first follows the known way there (below) |
| `scroll dir` | Move the menu cursor one row, UP or DOWN, to see more of a long list |
| `type text` | Type a name on a name-entry grid and confirm it |
| `confirm` | A: say yes, advance a text or a still screen, talk to what you face |
| `back` | B: cancel or close the menu you are in |
| `open_menu` | START: open the game menu (party, items, save) |
| `swap` | SELECT: mark the menu row under the cursor to change its place in the list |

The prompt lists the action forms on one line, then describes each action in plain words. The layout matters: on 23 logged walking screens the model chose `explore` 22 times this way and 3 times with form and (shorter) description merged, where it took single steps into walls instead (run `long_3`: no starter in 90 decisions).

An action the screen does not offer is not run and the journal says "not on this screen".

**Why named actions.** The prompt used to give the buttons and the model chose among them. In offline replays of logged prompts, SELECT was pressed 24 of 25 times on "select a Pokemon" prompts, and 0 of 100 times with named actions. These are replays of logged prompts, not live runs.

**Learned menu paths.** Code remembers which menu row opened which menu (§8). `pick` on a row that is not on the screen is carried out by code: it presses B or picks the row on the way, and stops if the screen is not as before. The state never lists these paths: listing them pulled the model off FIGHT.

## 6. Model calls

| Role | When | Module |
|---|---|---|
| `decide` | Once per decision, plus at most one retry. Its schema accepts only the actions the screen offers (§5) | `decide.act_list` |
| `label_layout` | The first sight of a screen layout, then per batch of new readout candidates (capped per layout) | `watch.see`, `teacher.label_layout` |
| `name_thing` | Each look worth a press, from at most 2 places ever, at most 6 per decision: a close-up of it and the two cells around it, described first and then named | `run._notice`, `teacher.name_thing` |
| `names_in` | Each text a fixed thing showed, once, without a picture: the proper names in it | `run._names`, `teacher.names_in` |
| `read_text` / `fill_blank` | Only for glyphs the letter table does not know; the same glyph set is not asked twice | `run._teach`, `teacher` |
| `keep` | `--intents` only: each new conversation line (battle text left out), once. Is it an errand, a note about a place, or chatter? 53 calls in `vb26_1` | `run`, `keep` |

Every call is logged to `calls.jsonl`, with prompt and output tokens. Replies are cached, so a repeated identical request costs nothing.

**Models.** The default is local Ollama `gemma4:e4b-it-q4_K_M`. Hosted models use `--model <provider>/<model>`: openai, anthropic, gemini, deepseek, openrouter, groq, or any OpenAI-compatible server (`compat/<model>`). Keys come from `.env`; adding a provider is one entry in `agent/model.py:PROVIDERS`.

**GPU guard.** A local model refuses to start if more than 2048 MB of GPU memory is already in use. Our own warm Ollama model is not counted. Hosted models skip the guard.

## 7. The state text (`card.state`)

Capped at 9,000 characters (about 3,500 tokens). The map is never cut. In order:

- **Screen:** what kind of screen this is and how it works, from measured signs only (`card.screen_line`). Information for the model: the screen line says how the screen works, and the actions the screen offers (§5) are the only ones the reply may name.
  - *a place you walk in:* a direction press moved or cut in this area, or the player walked in through a door.
  - *an open screen not yet walked:* no box, and no direction press has tested it yet. The map is still shown.
  - *a still full screen:* 3 or more direction presses here, all bumped, none moved (a title, a cut-scene, a picture). The map is left out, and the line ends "confirm or open_menu usually moves such a screen on."
  - *a name-entry grid* (`keyboard`: 3 or more rows of single letters): a field to type into, not rows to choose. It points at `type`, and its rows are headed "Grid rows (letters, not choices)".
  - *a menu / a battle menu:* the cursor row, and `pick` with the row's text, which moves the cursor there and chooses it in one action. The line says nothing about buttons. Replayed battle prompts where gemma4 pressed A on GROWL while meaning SCRATCH: with `pick` named it used `pick` 12 of 12 times and chose SCRATCH by name, against 12 of 12 bare A presses without. A battle needs the teacher's `battle` label **and** its measured sign, two health bars drawn alike (`Watchers.pair`, `s.battle`). The same flag drives battle column grouping and the status line.
  - *a picture a menu opened* ("back usually closes it"), *a text box.*
- **Where:** the place by its label or measured description, and its visit count.
- **Status:** readouts named by the watchers (health bars, numbers).
- **Instructions:** the user's steer lines, when there are any (see Steering).
- **Goal:** the actor's own goal if it set one, else the run's `--goal`. With `--intents` and a reminder open, the reminder lines take its place:
  - **Due:** "Reminder you set at decision N (when …), now due: …".
  - **Where it is:** where its somebody last answered an A press, by mark, with "You stand next to it now" when that is so.
  - **The answer line:** the reply must then also give `reminder_seen` and `reminder` (§13).
  - **Not due yet:** "For later …", with where its somebody last spoke.
  - **Notes:** notes about the current place.
- **Said:** the game's last words, verbatim, in up to 8 lines of 100 characters. A text box that scrolls repeats its last row as the next box's first; repeated rows are dropped and the rest packed (`card.said_lines`), so a whole conversation fits.
- **Screen:** on a world screen, the ASCII map around the player (`@`): floor, walls, untested cells, numbered marks (`+` unusual cells, `*` unchecked things, `p o s d t` confirmed kinds, exit letters), the things not checked yet (4 at most), and known places with their links. On a menu, the rows and the cursor.
- **Last actions:** journal lines, each with what it measurably got ("bumped", "no change", "new text", "area a2").
- **Plan and repeats:** the last note (on a menu only), and the repeats code can see (the same action, the same place, nothing new). The last note is left out after an action that gave nothing (`journal.dead()`). Offline replay of logged prompts: the model repeated its last plan 54 of 55 times with the line, 13 of 55 without.
- **Ways on (last, world screens, `card.ways`):** one action a line: a place a road sign names that was not found yet, each side of this place with untried edges, other places that have some and a known route leads to. With no way on left, the unchecked things of this place close the state instead. The model picks mostly from the list it reads last (see "What comes last"). Open errands come first (`Intents.ways`):
  - **Due, in this room:** "check !3: where OAK last answered when you pressed A; your errand: …". In replay (E11) this went to Oak 42 of 42 times, against 10 of 42 with the Where line alone.
  - **Pending:** "explore a5: where OAK last spoke …".
  - **Caution:** the due line stays first for as long as the reminder is open, even after the errand is done (§13, gap 1).
- **Leaving a menu (last, `card.leave`):** after 3 decisions on menus with nothing new, outside a fight: how long it has been, and that `back` leaves.

## 8. Memory (run folder)

Each run writes to `runs/<NAME>/` (or `$AVATAR_RUNS/<NAME>/`). Running again into the same folder resumes from its memory.

| File | Contents |
|---|---|
| `trace.jsonl` | One row per decision: step, screen, place, tile, frame, choice, actions with wakes, outcome, calls, ms |
| `presses.jsonl` | The buttons pressed per decision |
| `calls.jsonl` | Every model call |
| `frames/` | The settled frame each decision saw |
| `memory/journal.jsonl` | Every action with its wake, effects and what it gave |
| `memory/` (map, records, `texts.jsonl`, `self.json`, `notebook.json`) | Map, linked records, game text, player name, viewer notebook |
| `menus.jsonl` | The press record: each press, what it did, and what an A or B on a menu led to. `menu` is the menu's key (its layout and row texts) |
| `runs/menus/<game>.json` (shared by every run of one game, not in the run folder) | Learned menus: `rows` (the row texts of each menu seen) and `rec` (how often each row's A or B led where). Loaded when a run starts. A run saves only what it noted itself, every 10 decisions and at the end. `<game>` is the `--game` name in lower case, letters and digits joined by `_` (`game` when none) |
| `steer.txt`, `instruction.txt` | The user's live instructions and the run's briefing (see Steering) |
| `looks.jsonl`, `letters.jsonl` | Per-run tile looks and letter table, seeded from `runs/looks`, `runs/letters` and `runs/eyes` (`seed_stores`) |
| `truth.jsonl`, `checkpoint/NNNNNN/` | `scripts/run_agent.py` only: RAM truth per decision. Every 5 decisions it saves `pyboy.state` and `player.pkl`, the agent's whole memory gzipped (about 470 KB). `--from` a checkpoint copies the run and carries on: the inputs match the original until the model's own sampling differs. Runs before 2026-12-14 have no `player.pkl` |
| `memory/said.jsonl` | Each conversation line: speaker, how it came up (facing, by itself), the cell faced, the area and the decision |
| `memory/intents.json`, `intents.log.jsonl` | `--intents`: open reminders and place notes, and every add / due / shown / handle / done event |

## 9. Evaluation

RAM truth (`truth.jsonl`, from `scripts/run_agent.py`) is the yardstick. Pokémon Red milestones, each holding at the first truth row with:

| Rung | Condition |
|---|---|
| M0 | Left the bedroom (map 37), left the house (map 0), reached Oak's lab (map 40) |
| **M1** | Starter Pokémon: `party > 0` |
| — | First battle ended; reached Route 1 (map 12) |
| **M2** | Route 1 `y <= 12`, or Viridian City (map 1) |
| **M3** | The parcel in the bag (from the Viridian Mart, map 42), then gone from it in Oak's lab (map 40) |
| M4 | Viridian Forest (map 51). The road north of Viridian opens only after M3 |
| M5 | Pewter City (map 2) |
| M6 | `badges` >= 1 (Boulder Badge). The `badges` column is the most held in the run, 8 at the end of the game |

`python scripts/score_run.py RUN [RUN ...]` prints two tables per run.

**Milestones (from `truth.jsonl`):** the first decision of each rung, and also:
- `in_battle`: decisions with a battle open.
- `whiteouts`: a battle that ends on another map at full health, i.e. the party fainted and was sent to be healed.
- `last_new_map`: the decision of the first visit to the newest map seen. Well before `decisions`, it means nothing new was reached in the rest of the run.

**Behaviour (from the run's own logs; `-` when a run lacks the log):**
- `longest_repeat`: the same choice text in a row, and the decision it started at.
- `goal_set`, `place_name`: decide replies that filled these optional fields.
- `reminders_open`: reminders still open at the end, and how often the most-shown one was shown.
- `decide_tokens`: the median prompt tokens of a decide call.
- `model_s`: total model time.

This is enough to tell a stall from slow progress without reading the trace. For example, `vb26_1` shows `60x@141`, `1 (shown 72)` and `last_new_map` 110 (§13, gap 1).

The checks in §11 start from two saves and count, per run, the decision the starter was taken (`party > 0`), when the battle ended (`battle == 0`) and the lowest `y` on Route 1:

- **House save:** `runs/brief_boot_2/checkpoint/000010` (upstairs in the bedroom, before Oak's scene). 30 decisions, 3 runs.
- **Battle save:** `runs/gemma_orient_1211/checkpoint/000030` (the rival battle has just begun). 15 decisions, 3 runs.

Three runs per setup is the floor: single runs misled more than once (§11). The `vb*` runs from 2026-12-12 on are one 200-decision run per change. M2 among them ranges from 39 to 102 with no change between some of them, so a gain of less than about 30 decisions from one run is noise.

**Testing a fix where it fails.** Rather than run from boot again, resume from the checkpoint just before the failure with `--from runs/NAME/checkpoint/NNNNNN` (§0). The first three M3s came this way (`vb23_r1`, `vb24_r2`, `vb25_r3`).

## 10. Tests

`python -m pytest` runs the suite: 518 pass, and 4 skip when local run data or a checkpoint is missing. It is hermetic (no network, model or ROM), runs in parallel by default (`-n auto`) and takes about 10 s. The suite checks code, not play: behaviour is measured only by runs and by offline replays of logged prompts. The rules are in [testing.md](testing.md). CI runs it on every PR after `pip install -e ".[dev]"`.

## Design notes

### Map from the scroll tracker, and fresh boots

- The map now follows the scroll tracker even when the player presses nothing. When the screen scrolls after a door's blank (Oak's escort), or between presses (a scripted walk), the map moves the player there. It marks the cells walked and counts them in the area's `carried` (saved in map.json).
- An area the game walked the player through is called a place you walk in: "the game walked you here; the screen scrolled with you". Before, a room entered by escort said "not yet known to be a place you walk in", with no map, and the actor only talked to Oak (`gemma_boot_1211`, decisions 23–30).
- `--boot` deletes the run's folder first, so a fresh game never loads an earlier run's journal, map, notes or name. The shared terrain labels (floor/wall per look) are copied in, read-only.

### Exploration ledger (places and leads)

Diagnosis (gemma_boot2_1211): the agent saw only the current room in detail. Places was a bare link list, so it could not tell that the town still had an open north edge while it was indoors. `explore` took the nearest untried edge of the current room, or the room's rim (its door first) when none was left, so it walked out of each finished room and bounced between rooms. Measured on that run's final map: town 37 untried edges, lab 21, both house rooms 0.

- **What is left in each place** (`Map.leads`, `card.left`): every Places line ends with "Left to try: north 14 edges, east 18 edges, …, 5 things to check; about 13 steps away." or "Nothing untried left here." Edges are untried presses by the side they face. Things are the cells the map marks `*` that no A press has reached. All of it is measured from the map; nothing is named for the model.
- **Explore across places** (`Act.explore`): with no place given, this place's untried edges first. When none are left, it travels (`Map.trip`) to the nearest place that has some and explores there. The rim and its door are only the fallback when no place has anything left. `{"do":"explore","place":"a4","side":"north"}` goes there and tries only that side.
- **Working on** (`s.lead`, `card.working`): the lead explore last worked on is shown as "Working on: exploring a4 north since decision 13; 12 edges left there." until it is done, then "Finished: …" once.
- Offline bench (gemma4, 4 wander prompts in the house × 3): the ledger text alone changed nothing (0 of 12 left for the town in either variant; explore 3 of 12 in both). The change in behaviour has to come from explore itself.

Fixes found by the ledger boot runs (gemma4, 40 decisions each):
- **The door you came out of is not untried** (`untried` skips `way_in`): explore went out of the house, took the door's own edge as the town's first untried edge and walked straight back in (`gemma_ledger_1211`, decision 28).
- **What is left to try never lies through a door** (`Map.reach`, used by `untried`, `ways`, `rim`): the town's top untried edge was behind the house door, so explore walked through it (`gemma_ledger2_1211`).
- **A walk stopped by a text and walked back is a turned-back edge** (`go` sets `tried`; `turned` counts a text read again). Oak's "Don't go away yet" fired on the way to the lab's south edges 12 times, and the edges stayed untried (`gemma_ledger3_1211`).
- **explore says why it did nothing**, on the journal line: "no untried edges left in a6; 3 things not checked there (*6 *7 *9: check); places with untried edges: …".
- `okey` keys an explore lead by place and side (a refused explore crashed the run).

| Run | Reached town's north edge (Oak's stop) | Lab | Starter |
|---|---|---|---|
| gemma_boot2_1211 (before the ledger) | never in 30 | never | no |
| gemma_ledger_1211, gemma_ledger2_1211 | never in 40 | never | no |
| gemma_ledger3_1211 | 18 | 19 | no (stalled on Oak's turn-back) |
| gemma_ledger4_1211 | 21 | 22 | no (explored past the balls 8 times) |
| gemma_ledger5_1211 | 13 | 14 | no (walked beside the balls, never pressed A; the balls then left the map) |

### Repeats, progress and orientation

- **Seen before** (`player/history.py`, `History`): each decision starts from a fingerprint: on a place the area, cell and facing; on a menu the layout and the row under the cursor; else the screen kind and the last text. When the current fingerprint was seen in the last 12 decisions, the state says so: "Seen before: you were in this same state (a5 (5,4) facing RIGHT) at decisions 10, 12, 14, and nothing new came of it. What you did from here: use RIGHT x3." When the last 2p+1 states repeat with period 2–4 and nothing new came of them: "You are going round a loop of 2 states …".
- **Progress tally** (`history.progress`): "Progress in the last 10 decisions: 0 new places, 1 new text, 0 other changes, 79 cells explored. Last new thing: decision 25 (text '…')." It replaces "Your last N actions gave nothing new".
- **Player facing follows the game's own moves** (`Map._carry`): a straight walk the game made (Oak walking the player back) sets the facing. Checked offline against RAM on 20 saved states: the map's facing was wrong 6 times, all after such a walk back.
- **Other characters' heading** (`Map.heading`): a tracked sprite that moves one cell keeps that direction, shown as "person at (3,3) mark p1, last moved LEFT". Offline against RAM, a sprite faced the way it last moved 30 of 33 times. Reading facing from a sprite's pixels was not reliable: exact looks do not carry across maps, and tolerant matching reached only 0.6–0.7.
- **An emptied cell loses its marks** (`Map.emptied`, `Map.nothing`): when the last A press facing a cell showed nothing, the cell has no `!`, no `*` and no tracked sprite, until a later A shows text there. The emptied spot of a taken starter ball differed from the cell's usual look, so it was read as an unnamed sprite "nobody has pressed A at yet" while the same state listed its text: `ph_2` lost decisions 14–25 in the lab, mostly pressing A at it.
- **A bumped odd cell stays a `*`**: the starter balls are odd cells. Once the agent walked into one, the map drew it as a wall and the agent lost the balls (`gemma_hist_1211`).
- First fresh boot to the starter (`gemma_orient_1211`, gemma4, 40 decisions): Oak's stop at 13, lab at 14, starter at 23 after "Seen before: … at decisions 20, 21 … explore x2" (the model switched from explore to `use RIGHT` on the ball). Nickname RED, rival battle won at 39 (SCRATCH by pick), out of the lab at 40.

### Steering

The user can give the agent instructions it must follow: `--steer "..."` at start (repeatable), and lines in `runs/NAME/steer.txt`, which `run.steering` reads again before every decision, so a running agent can be steered. The state shows them at the top, before the goal: "Your user's instructions (follow them; they come before your goal and plans): - …". The system prompt says to follow them ahead of the agent's own goal and plans. Nothing in code enforces them; they are instructions, not gates. Example: `--steer "Do not nickname your Pokémon."`. A line that first shows after the run started is marked "(new: added at decision N)" for 5 decisions. The live viewer has a text field that appends a line to the shown run's `steer.txt`.

A briefing for the whole run goes in a text file: `--instructions FILE` copies it to `runs/NAME/instruction.txt`, read once at start (a resumed run keeps it). It is put in the system prompt after the game notes, under "Your user's briefing for this run …", so it is the same on every call. It can say what you want, give facts, and say what each control does, which comes before the game notes. Example: `docs/instruction.example.txt`.

Keep instructions plain: "when the game offers one, answer NO" made gemma4 press SELECT six times hunting for a nickname prompt and decline the starter itself (`gemma_steer_1211`); offline, the plain wording picked YES on the starter 3 of 3 and never pressed SELECT.

### Things to check (`player/things.py`, `Map.to_try`)

The loop is: explore, notice, try, learn, reuse.

- **Why.** In 68 runs and 278 outdoor decisions no outdoor sign was ever read. A sign was one `*` among up to 28, `explore` never pressed A, and what an A press did was kept in that run's own look table and lost.
- **Notice.** `name_thing` shows the model a close-up of each new look and asks for a description, then the kind. On 34 areas no run had visited, 14 of 31 signs were named signs this way and 4 of 32 when boxed on the whole screen. Of 30 things earlier runs had pressed at, all 18 that showed a text were named a person, an item or a sign, and 6 of the 12 that showed nothing were not. Asking what a player could do with the thing instead failed (0 of 18). Looks a walk only passed are named from the pictures the map keeps.
- **Learn.** Every A press is counted for the look it faced: text (with its first page) or nothing. A press outranks the guess. No look in 39 logged runs ever did both, so what one did, the next one drawn alike is expected to do. Two presses with nothing leave a look out.
- **Reuse.** `runs/things/<game>.json`, read at the start of every run of that game. Runs add their counts to it.
- **Offer.** The state lists up to 4 things here nobody has checked, best first: one like it showed a text, then signs, people and items, then unknown, then doors. Scenery and duds are left out and get no mark. The list stands before the places, not last (see "What comes last").
- **Known.** A fixed thing that said the same words in two places (a bookshelf) is known and left out (`Things.did`, `alike`). Signs share one picture but differ in words (`varies`), and people and items are never left out this way.
- **Try in passing.** `explore` checks what it comes by: anything on screen, at most 10 steps away, that may have something new to say or give, each once (`_Act.passing`). Left to the model one by one, checking took 37 of 80 decisions in `long_9`, and 77 of 129 checks over five runs gave nothing.
- **Its own picture.** What a press showed is kept under the cell's stored look (`Map.faced`): on screen the player's head covers the cell above, so a sign read from below was learned under a picture never seen again.

### Named places (`player/signs.py`, `Map.signed`, `Map.region`)

Outdoors several towns and roads are one place to the map: no screen cut lies between them. Signs give them names.

- **Reading a name.** A text shown by a fixed thing (not a person) goes to the model once, which lists the proper names in it (`teacher.names_in`). `signs.heading` takes the first one when it is a town, a road or an area and the text opens with it; on a road sign, the others of that kind are the ends it leads to. On 104 texts, 12 from other games, 36 of the 37 that name a place came out right and 64 of the 67 others gave no name. Asking the model directly what a sign names was right for 1 of 23.
- **Splitting the map.** Between two signs with different names the place is cut along the straight line where the looks of the ground change most, then again on each side while it holds more than one name (`signs.split`). On partly explored maps of area pairs not used for tuning, 88% of the cells got the right name; the nearest sign gives 84%, one name for everything 67%. With one name read, how far it reaches is said to be unknown.
- **Places only read about.** "ROUTE 1 PALLET TOWN - VIRIDIAN CITY" names a town no sign has been found in. When the road's other end is known, the new one likely lies the other way (8 of 10 ends of the game's road signs). It is listed as not found yet and can be explored by name: untried edges further that way come first (`Map.toward`). Simulated over 42 pairs of areas no run had visited, the next area took 33 steps at the median, 126 with the nearest edge first. The same ranking did not help a plain `explore <side>`, which is unchanged.
- **Live (`try_8`, one run of 40 decisions from outside the lab).** Both signs were read and the map was split into the town and the road. Viridian City was listed as likely north from decision 24 on; the model never chose it by name, and the run ended on Route 1.
- **A person is checked, not walked to.** In 67 logged decisions the plan was to reach a person and the action was `walk_to` with coordinates, which the model misreads (10 of the 47 targets named by mark were that mark's cell). The action lines now say that `check` is the way to a person: on replay it was chosen 28 times, 6 before.
- **Speed.** `LookTable.expect` keeps its answers until a press changes them: listing the places of a 2,300-cell map went from 1.4 s to 0.1 s, with the same result.

### What comes last (`card.ways`)

`long_4` reached Viridian City at decision 63. The versions after it read more and got there later or not at all: town took 13 to 27 decisions before the starter instead of 3, the lab 13 to 15 after it instead of 4. Only the lab before the starter got faster (3 to 12 instead of 22), through `check`. Two changes caused it: the list of unchecked things closed the state, and `explore` stopped each time a new thing came into view.

Logged decisions were asked again with the state laid out another way. *Moving on* counts `explore` or a way out where that was right.

| Layout | Moving on, 49 moments | North or a named place, 29 outdoors | Characters |
|---|---|---|---|
| Things to check last (before) | 9 | 1 | 5,224 |
| One closing list, ways and things | 29 | 10 | 5,357 |
| Ways last, things in the middle | 41 | 18 | 5,369 |
| The same, without the plan line | 45 | 24 | 5,294 |
| The same, shorter (shipped, with 8 lines of game text instead of 3) | 46 | 26 | 3,557 |

On 52 moments of other runs, not used for choosing: 7 before, 51 with the last layout. No layout made the model go to a Poké Ball by itself more than 3 of 13 times, so trying things is part of `explore` and the model chooses the direction.

Three runs from power-on, 80 decisions each (decision numbers; the opening up to the starter is the same in all three, so that part is one sample):

| Run | Lab | Starter | Battle over | Route 1 | Viridian City | New texts |
|---|---|---|---|---|---|---|
| `long_4` | 12 | 32 | 50 | 52 | 63 | 55 |
| `long_9` (before) | 35 | 47 | 68 | - | - | 73 |
| `long_11` | 7 | 11 | 31 | 35 | 51 | 93 |
| `long_12` | 7 | 11 | 29 | 31 | 46 | 83 |
| `long_13` | 7 | 11 | 30 | 32 | 44 | 88 |

Two things stopped earlier runs and are fixed: one turn-back is no proof (the scene Oak starts by himself during a step closed the lab door for 35 decisions, so an edge is turned back after two, or once when the text came before), and `explore` talks to nobody within 4 cells of somebody it talked to (a man who turned looked new and was asked 5 times). The arrow that waits for a press, far behind the last word, is not taught as a letter: it was read as an `a` and made old texts look new.

### Back from a battle, and people who walk

- **The same place after a box.** When a battle or a menu closes, the place is the old one if the screen matches it, or if no place matches and 70% of the cells agree where the player stood when the box opened (`Map._returned`). In `long_9` the lab agreed on 76% after the rival battle, because the rival and a ball were gone; the usual bar is 80%, so the lab became a new place and was explored again for the last 12 decisions. No other room came over 62% of the lab at the same spot. The held spot is tried first, and a place stored twice counts as the same when this one fits as well.
- **Sent home.** A box that closes on other ground (a lost battle) lands in a known place, with no door linking the two, when 80 cells are known there and 90% agree (`Map._whole`): none of 769 screens fitted a place it was not in so well.
- **A blank only the scroll tracker saw.** It starts its count again, so the map has to hear of it: a computer switched off had put the player 14 cells away on the map (`_Act.press`).
- **Following.** `check` on a person aims at where the person stands after every step (`_Act.go` with `who`), and tries again when they walk on before the press. It used to walk to where the person had been. Same starts, no model: 64 of 66 checks got an answer, 58 of 66 before; the gain is in the first town (24 of 24, 18 before), the two areas no run had visited did not change (40 of 42 both).

### A plan repeated word for word

The state shows the model its plan of the last turn. When two decisions in a row gave the same plan and the last one gave no new text, place or change, the line is left out (`Journal.dead`). In `long_7` the model wrote the same plan 15 times and walked after a person who kept walking. On the 29 logged prompts like this one, `walk_to` was chosen 15 times with the line and 2 times without it.

### Moving water (`senses.outcome`)

A press is judged from the frames either side of it. Moving water changes too much of the picture, so 23 to 31 of 70 presses read as events in two areas and exploring stopped at every press. On a walking screen the cells that kept their picture now decide: more of them lie one cell along (moved) or where they were (blocked). Checked against the game's memory in 15 outdoor areas; one road still reads 8 of 53 steps as bumps.

### Press record and learned menu paths (`player/menus.py`)

Every press goes through `act._Act.press`, which classifies what it did from the screen before and after it: moved, bumped or changed place on a world screen; opened, typed, moved the cursor, closed, changed screen or nothing on a menu; showed a text or nothing on a text box. A menu is named by its layout and row texts (`card.menu_key`), so a cursor move is not a new menu. An A on a menu row and a B on a menu record their outcome (`opened K2`, `back to K1`, ...). It is all logged to `runs/NAME/menus.jsonl` and kept on `Sensed.menus`.

An A on a row that opened another menu is a known way. `pick` on a row that is not on the screen follows the way (§5). Only rows whose A always opened a menu are used on the way; a row that ever did something else, such as a move that fights, is never pressed there. Code presses B, or picks the row on the way, and stops without pressing A on a row it did not find if the screen is not as before. The ways are kept in `runs/menus/<game>.json` (§8), so the next run of the same game starts with them.

The state does not show the ways. A menu map in the state was tried and dropped: it pulled gemma4 off FIGHT into ITEM and RUN mid-battle (1 of 3 rival battles ended in 15 decisions, against 3 of 3); replayed without it, FIGHT 12 of 12. An `explore` for menus was built too and never called in 6 runs, so it was dropped.

### The box test (`senses.layout`)

A box is a ruled rectangle. A ruled roof can pass that test too: the Viridian Mart roof did, and was read as a dialogue box, so every walking action was refused there (`long_1` decisions 87–100). A box now also needs blank paper inside: at least 20% of the glyphs inside it are uniform (`PAPER`). On 740 boxed frames the blank share was 0.41 to 1.0; the Mart roof has 0.0. Real boxes keep their layout key, so a box's key does not change with its words. Frames check: `runs/long_1/frames/000087.png` (roof) reads open, `000046.png` (dialogue) does not. Across all 1,767 frames of `runs/` only the five roof frames (long_1 steps 87–91) changed key.

## 11. Progress (gemma4 e4b, local)

Runs named `NAME_1..3` are 3 runs of one setup. The runs are kept locally under `runs/` (not in git).

| Date | Runs | What changed | Result |
|---|---|---|---|
| 12-10 | `spec_check_1210` (boot, 30) | the one-brain actor, as first built | No progress: SELECT pressed 11 times on NEW GAME, then the title screen walked as a place |
| 12-10 | `screen_line_1210`, `screen_line2_1210` | the Screen line says what kind of screen it is and how it works | Game started at decision 1; Oak's lab by 16, then 12; no starter |
| 12-10 | `popup_fix_1210`, `reactions2_1210` | walks stop at a box; the result line reports the game's reactions; `Next to you` | Lab by 17; the ball was named next to the player, the model explored for an exit instead |
| 12-10 | `gemma_lab3_1210` (lab save, 15) | `type` walks the cursor to each letter | Starter at decision 2, rival battle reached |
| 12-10 | `ds_reactions2_1210` (boot), deepseek-flash from the lab save | hosted model, same state | From boot: no lab (never went north into the grass). From the lab save: starter at decision 2, rival battle by 8 |
| 12-11 | `gemma_lab5_1211` (lab save) | a battle bar that drops counts as progress; menu results name the cursor | SCRATCH every turn instead of toggling; battle lost on HP |
| 12-11 | `gemma_ledger_1211` .. `gemma_ledger5_1211` (boot, 40) | the exploration ledger, fixed one step at a time | Oak's stop never → at 18, 21, 13; lab at 19, 22, 14; no starter |
| 12-11 | `gemma_orient_1211` (boot, 40) | repeats, the progress tally, facing and headings | **First starter from boot** (decision 23); rival battle won at 39 |
| 12-11 | `gemma_steer_1211`, `gemma_steer2_1211` (boot, 40) | steering | Over-specific wording backfired (declined the starter); plain wording: starter 32, no nickname |
| 12-11 | `w_none`, `w_mark`, `w_steer`, `w_sys_mark` (house save, 30, ×3 each) | marks where A found nothing (as a patch); a briefing by `--steer` or in the system prompt | Starter: none 1 of 3; **mark fix 3 of 3** (19, 23, 27); steer brief 0 of 3; system brief + mark fix 1 of 3 |
| 12-11 | `b123_1..3` (house save, 30) | mark fix, explore nearest first, packed game text (`d042794`) | Starter 3 of 3 at 11, 15, 16; one run reached Route 1 at 29 |
| 12-11 | `ins_1..3` (house save, 30) | `--instructions` with the example briefing (`dfaf048`) | Starter 0 of 3: "Oak gives you…" read as Oak being in the bedroom they started in; two runs kept walking at blocked or unreachable cells there (the map was right: checked against RAM) |
| 12-11 | `bat0_1..3` (battle save, 15) | baseline for battles | Battle ended 3 of 3 (13, 14, 13); only FIGHT, SCRATCH, GROWL picked |
| 12-11 | `mh_1..3`, `bat1_1..3` | a menu map in the state and `explore` on menus | House: starter 14, 12, 10. Battle ended only 1 of 3: the menu map drew the model into ITEM and RUN. `explore` on menus never called. Both dropped |
| 12-11 | `ph_1..3`, `bat2_1..3` | the press record, passive only (`3f26f34`) | House: starter 16, 10, 10; one run on Route 1 at 25. **Battle ended 3 of 3 (9, 15, 11), then Route 1 in 2 of 3** |
| 12-11 | `long_1` (boot, 100, `--live`) | emptied cells lose their marks; `go`, `recall`, `remember` removed; new name hint | **First M2, from boot**: starter 42, rival beaten 65, three wild battles won, Route 1 `y` 7 at 81, **Viridian City at 86**. Then stuck for the last 14 decisions: open ground read as a text box. One run only |
| 12-12 | `long_4` (boot, 82) | named actions per screen, learned menu paths | Starter 32, Route 1 52, **Viridian City at 63** |
| 12-12 | `long_7`..`long_9` (boot, 80) | `check`, things and signs, named places | Read more, slower: starter 36 and 47, Viridian not reached; the unchecked-things list closed the state |
| 12-12 | `long_11`..`long_13` (boot, 80) | ways on last, checks in passing, menu leave line, two turn-backs, no second talk nearby, the waiting arrow is no letter | **Starter 11, Route 1 35/31/32, Viridian City 51/46/44** in all three; 83–93 new texts (`long_4`: 55). Details in "What comes last" |

| 12-12/13 | `vb10_1`..`vb22_1` (boot, 150–200, `--intents`) | reminders from conversation (`keep`, `intents`); connected places; routing back into a room entered on a scripted walk; routes round standing people; spelled-out reminder answers (E10: false parcel "done" 21/27 → 6/27); one silent A press is no answer; to-check cap 8 | Parcel taken in 12 of the 13 full-length runs (decisions 61–129); M2 39–102; no M3. Runs back in the lab failed there: Oak drawn as a wall, not offered, or cut from the list |
| 12-14 | `vb23_1`, `vb23_r1` (from 125) | the look table majority-votes wall/floor (Oak's look had been learnt as floor) | Boot: no M3. **First M3, resumed: decision 140** |
| 12-14 | `vb24_1`, `vb24_r2` (from 110) | a room is drawn whole when it fits; the Where line points at the cell where the errand's speaker answered A | Boot: no M3. Resumed: M3 at 126 |
| 12-14 | `vb25_1`, `vb25_r1..r3` | "You stand next to it now"; the due errand's `check` way listed first (E11) | `vb25_r3` (from 95): M3 at 96, then **Viridian Forest (M4) at 124**, the furthest any run has got |
| 12-14 | `vb26_1` (boot, 200) | the same, from power-on | **First M3 from boot**: starter 22, M2 62, parcel 110, M3 129. Then 71 decisions checking Oak (§13, gap 1) |

Milestones reached so far (§9): M0–M2 from boot in most runs. M3 from boot once (`vb26_1`) and from checkpoints 3 times. M4 once, from a checkpoint (`vb25_r3`). No badge.

## 12. How the state engine performs

Measured over the decide prompts of the 7 boot runs before the fixes (277 decisions) and the 6 current check runs (135 decisions).

| | Before (boots) | Now (house save) | Now (battle save) |
|---|---|---|---|
| State text, median / max characters | 4,005 / 5,854 | 2,818 / 6,334 | 2,439 / 4,759 |
| Prompt tokens per decision (median) | 2,511 | 2,152 | 2,062 |
| Decide call time (median) | 865 ms | 755 ms | 683 ms |
| `explore` gave something new | 39 of 116 (34%) | 13 of 20 (65%) | — |
| `use` gave something new | 6 of 46 (13%) | 7 of 21 (33%) | — |
| `pick` gave something new | 21 of 53 (40%) | 19 of 34 (56%) | 23 of 37 (62%) |
| `walk_to` / `step` gave something new | 2 of 54 | 1 of 10 | — |

The two phases differ (boots spend longer in the house and town), so read the rows as direction, not exact gains.

**What the model acts on.** About one action per decision. `explore` and `pick` carry the run; `use` on a named mark gets the starter. Over 1,667 logged decisions `recall`, `remember` and explore's `side` were used 0 times and `go` 5 times, so `go`, `recall` and `remember` were removed (`side` is not in the JSON schema, so the model cannot give it). The progress tally is in almost every prompt, "Seen before" in 10–20%, and after a "Seen before" the model switches to a different action about 60% of the time.

**What worked: correcting facts at their source.** Every lasting gain came from making a measured fact true or fuller, with no new instruction to the model:
- a spot where A found nothing stopped being marked untried (the model had gone back to such marks up to 20 times);
- explore takes the nearest untried edge (it had walked 20 steps south past an edge 5 steps away);
- repeated text rows were dropped, so the line about the three balls in the lab stopped falling out of the window.

**What did not work: lines that suggest what to try.** The ledger's "left to try" text alone changed nothing offline (0 of 12). A menu map listing other rows pulled the model off FIGHT mid-battle; without it, FIGHT 12 of 12 in replay. Briefings and over-specific steering are read literally by a 4B model: "select" became the SELECT button, "Oak gives you your first Pokémon" sent it looking for Oak in the bedroom, "answer NO" made it decline the starter.

**Passive learning.** The press record logged 1,316 presses in the 6 current runs: on walk screens 664 moved, 99 bumped, 9 changed place; on text boxes 268 moved the text on; on menus 46 cursor moves, 28 opened another menu, 50 showed a text. The state does not show it. Code uses the menu outcomes for learned menu paths (Design notes, press record), which add no prompt text.

**Observations on current behaviour.**
- Failures come both from false facts (the emptied ball cell, §13) and from bad choices on true ones: the briefed runs walked at unreachable bedroom cells for up to 29 decisions although every line said so.
- It does what the state's words say, literally. Plain facts help; anything phrased as a suggestion becomes the action.
- It uses the simplest verb that fits and almost never uses optional arguments.
- After the rival battle it heads out of the lab and into town on its own, and reaches Route 1 in some runs.

## 13. Current gaps

Ranked by how much of a run each costs. The numbers come from `scripts/score_run.py` and the logs of `vb20_1`..`vb26_1` (200 decisions each, gemma4 e4b, `--intents`). Reproduce a row with `score_run.py` or by reading the run's `trace.jsonl` and `calls.jsonl` at the decisions given.

### 1. Nothing measured says a task is finished

**The fault.** A due reminder closes only when the model answers "carried out", or when its `until` condition holds. The errand from the Mart is "deliver the parcel, when PROF. OAK is in sight", with no `until`. The fact that proves it done, the parcel leaving the bag, is not something the agent observes: it has no view of the bag, the party or health outside a battle.

**What happened.** In 3 of the 4 runs that delivered the parcel, the model said "carried out" one decision after the handover: `vb23_r1` 140 → 141, `vb24_r2` 126 → 127, `vb25_r3` 96 → 97. In `vb26_1` it never did:
- It answered "working on it" 72 times (`memory/intents.log.jsonl`, decisions 129–200).
- The first Ways line stayed "check !3: where OAK last answered …; your errand: deliver the parcel".
- It checked Oak 71 times, the last 60 in a row (`longest_repeat` `60x@141`), and heard "POKéMON around the world wait for you" 68 times. "Got: nothing new (Nth time)" on every journal line did not change the choice.

That is 36% of the run, after the best result so far. The E11 line that made M3 possible is the line that held it there.

**Options raised, none chosen:**
- A generic bag/party sense, read from the game's own menu.
- Let "nothing new N times" demote a due errand's Ways line.
- A measured `until` on errands of the "give X to Y" kind (X left the bag).

Principle 2 (code never marks a goal done) bears on the last.

### 2. No direction once the errands run out

**The fault.** The actor's own `goal` and `place_name` are optional reply fields. gemma4 filled neither in 0 of 1,480 decide replies (`long_13`, `vb20_1`..`vb24_1`, `vb25_r1`, `vb26_1`). §12 notes it "almost never uses optional arguments". So the only direction is reminders, made from errand lines, plus `explore` and the Ways list. In Pokémon most of the next goals (the next town, the gym) are never said as an errand.

**What happened.**
- After M3: `vb23_r1` ended on Route 1 (decision 160) and `vb24_r2` in Viridian City (150). `vb25_r3` reached Viridian Forest at 124 (n = 1).
- The world model gives little to plan with. At `vb26_1` decision 140 the whole outdoors is one place, a4 "PALLET TOWN, ROUTE 1, VIRIDIAN CITY", with 292 untried edges. Every room is "aN no name". The lab is still "a5 no name read yet" after 16 decisions inside, although "OAK POKéMON RESEARCH LAB" was read at decision 36.

### 3. Battles take a third to a half of every run

**The fault.** Every battle menu row is one full decision (about 3k tokens of state), so an attack costs two (FIGHT, then the move). Move choice is the model's, and nobody tracks health between fights.

**What happened.**
- `in_battle`: 36–118 of 200 in `vb20_1`..`vb26_1`; 64 in `vb26_1`.
- Picks over those 7 runs: FIGHT 179, SCRATCH 171, GROWL 92, RUN 67, ITEM 18. That is GROWL on 35% of moves.
- `whiteouts`: 1–2 per run. In `vb26_1` it ran from a Pidgey at 2/23 HP (decision 92), walked onto Route 22 (93) and fainted (97), which cost about 13 decisions to walk back.
- Gyms need levelling, so this cost grows past M3.

### 4. False facts on the map

**What happened.** At `vb26_1` decision 140, inside the lab:
- `! (4,3)` is listed as showing "SQUIRTLE 5 CHAMP 5 19/ 19 Go! CHAMP!", which is battle text.
- `! (5,3)` is listed as showing "please visit us! …", which is the Mart clerk's line from Route 1.
- A look-alike count reads "one like it showed a text 27 of 27 times".

Text is credited to the cell faced when it appeared, even when the text came from elsewhere. Every lasting gain so far came from making facts like these true (§12).

### 5. Wasted decisions in the opening and in buildings

In `vb26_1`:
- Decisions 5–8 went to the bedroom PC's menu.
- Decisions 9–15 went to walking in and out of the house ("Oops, wrong side.").
- Decisions 111–115 in the Mart: `explore a5` gave route_failed.

The opening up to the lab is decided the same way in every run (bedroom 9, lab 17–20), so it is one sample, not many.

### 6. Prompt size and cost

- The median decide prompt is 1,660–1,800 tokens, but 3,300 in `vb20_1` and `vb26_1`.
- The Places block with its "heard" lines from far-away places was 3,985 of the 12,278 prompt characters at `vb26_1` decision 140 (about 1,300 of 4,040 tokens).
- A 200-decision run takes 300–390 s of model time and 490k–630k prompt tokens, all local.

### 7. Not built yet, needed later

These have no observation and no action yet:
- using items or the party menu outside battle, buying, the PC;
- HMs and field moves;
- puzzles (dark caves, spinner floors).

The bag and the party are not observed at all.

### 8. Evaluation

- One run per change since `vb10`. M2 varies 39–102 with no change, so single-run differences under about 30 decisions are noise.
- M3 has been reached 4 times, so nothing past it has been tested more than once.
- `score_run.py` now scores to M6 and badges, and prints the behaviour table (§9).

### Older, still open

| Gap | Kind | Evidence |
|---|---|---|
| At the rival's name menu the model picks the player's own name, which is not a row | model | `long_1` decisions 4–5 |
| Briefings hurt gemma4 (0–1 of 3 starters) | prompting / model | `w_steer`, `w_sys_mark`, `ins` |
| Learned menu paths are carried out by code and not listed to the model. Not yet checked live | harness | §8 |

## 14. Open questions

- **Finishing a task:** can a reminder close from something measured (gap 1) without code marking goals done (principle 2)? Where is that line?
- **Generality:** Pokémon Red is in every model's training data. A second, unfamiliar game is the real test of the generic core.
- **Small local model vs hosted:** gemma4 e4b gets to M2 from boot in most runs and to M3 once. Whether a hosted model (deepseek-flash is wired in) avoids gaps 1–3 has not been run at 200 decisions.
- **Briefing a small model:** is there a briefing form gemma4 does not take literally (facts only, no goals), or is the briefing a feature for stronger models?
