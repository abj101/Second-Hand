# Second Hand spec (v0.5, 2026-12-11)

This describes the system as it is built today, its progress (§11), how well its state works (§12) and what is still missing (§13). Earlier designs are in git history.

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
| `player/history.py` | Repeats and progress: the state each decision started from, and what came of it |
| `player/menus.py` | The press record: what each press did, learned passively and logged |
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
| `scripts/watch_run.py` | Live viewer (http://127.0.0.1:8765), with a steer box that writes to the run's `steer.txt` |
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
- **Instructions:** the user's steer lines, when there are any (see Steering).
- **Goal:** the actor's own goal if it set one, else the run's `--goal`.
- **Said:** the game's last words, verbatim, in up to 8 lines of 100 characters. A text box that scrolls repeats its last row as the next box's first; repeated rows are dropped and the rest packed (`card.said_lines`), so a whole conversation fits.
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
| `menus.jsonl` | The press record: each press, what it did, and what an A or B on a menu led to |
| `steer.txt`, `instruction.txt` | The user's live instructions and the run's briefing (see Steering) |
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

There is no scorer script in the repo; read `truth.jsonl` directly. The checks in §11 start from two saves and count, per run, the decision the starter was taken (`party > 0`), when the battle ended (`battle == 0`) and the lowest `y` on Route 1:

- **House save:** `runs/brief_boot_2/checkpoint/000010` (downstairs in the house, before Oak's scene). 30 decisions, 3 runs.
- **Battle save:** `runs/gemma_orient_1211/checkpoint/000030` (the rival battle has just begun). 15 decisions, 3 runs.

Three runs per setup is the floor: single runs misled more than once (§11).

## 10. Tests

`python -m pytest` runs the suite: 391 pass, and 4 skip when local run data or a checkpoint is missing. It is hermetic (no network, model or ROM), runs in parallel by default (`-n auto`) and takes about 20 s. The rules are in [testing.md](testing.md). CI runs it on every PR after `pip install -e ".[dev]"`.

## Design notes

### Map from the scroll tracker, and fresh boots

- The map now follows the scroll tracker even when the player presses nothing. When the screen scrolls after a door's blank (Oak's escort), or between presses (a scripted walk), the map moves the player there. It marks the cells walked and counts them in the area's `carried` (saved in map.json).
- An area the game walked the player through is called a place you walk in: "the game walked you here; the screen scrolled with you". Before, a room entered by escort said "not yet known to be a place you walk in", with no map, and the actor only talked to Oak (`gemma_boot_1211`, decisions 23–30).
- `--boot` deletes the run's folder first, so a fresh game never loads an earlier run's journal, map, notes or name. The shared terrain labels (floor/wall per look) are copied in, read-only.

### Exploration ledger (places and leads)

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

### Repeats, progress and orientation

- **Seen before** (`player/history.py`, `History`): each decision starts from a fingerprint: on a place the area, cell and facing; on a menu the layout and the row under the cursor; else the screen kind and the last text. When the current fingerprint was seen in the last 12 decisions, the state says so: "Seen before: you were in this same state (a5 (5,4) facing RIGHT) at decisions 10, 12, 14, and nothing new came of it. What you did from here: use RIGHT x3." When the last 2p+1 states repeat with period 2–4 and nothing new came of them: "You are going round a loop of 2 states …".
- **Progress tally** (`history.progress`): "Progress in the last 10 decisions: 0 new places, 1 new text, 0 other changes, 79 cells explored. Last new thing: decision 25 (text '…')." It replaces "Your last N actions gave nothing new".
- **Player facing follows the game's own moves** (`Map._carry`): a straight walk the game made (Oak walking the player back) sets the facing. Checked offline against RAM on 20 saved states: the map's facing was wrong 6 times, all after such a walk back.
- **Other characters' heading** (`Map.heading`): a tracked sprite that moves one cell keeps that direction, shown as "person at (3,3) mark p1, last moved LEFT". Offline against RAM, a sprite faced the way it last moved 30 of 33 times. Reading facing from a sprite's pixels was not reliable: exact looks do not carry across maps, and tolerant matching reached only 0.6–0.7.
- **A bumped odd cell stays a `*`**: the starter balls are odd cells. Once the agent walked into one, the map drew it as a wall and the agent lost the balls (`gemma_hist_1211`).
- First fresh boot to the starter (`gemma_orient_1211`, gemma4, 40 decisions): Oak's stop at 13, lab at 14, starter at 23 after "Seen before: … at decisions 20, 21 … explore x2" (the model switched from explore to `use RIGHT` on the ball). Nickname RED, rival battle won at 39 (SCRATCH by pick), out of the lab at 40.

### Steering

The user can give the agent instructions it must follow: `--steer "..."` at start (repeatable), and lines in `runs/NAME/steer.txt`, which `run.steering` reads again before every decision, so a running agent can be steered. The state shows them at the top, before the goal: "Your user's instructions (follow them; they come before your goal and plans): - …". The system prompt says to follow them ahead of the agent's own goal and plans. Nothing in code enforces them; they are instructions, not gates. Example: `--steer "Do not nickname your Pokémon."`. A line that first shows after the run started is marked "(new: added at decision N)" for 5 decisions. The live viewer has a text field that appends a line to the shown run's `steer.txt`.

A briefing for the whole run goes in a text file: `--instructions FILE` copies it to `runs/NAME/instruction.txt`, read once at start (a resumed run keeps it). It is put in the system prompt after the game notes, under "Your user's briefing for this run …", so it is the same on every call. It can say what you want, give facts, and say what each control does, which comes before the game notes. Example: `docs/instruction.example.txt`.

Keep instructions plain: "when the game offers one, answer NO" made gemma4 press SELECT six times hunting for a nickname prompt and decline the starter itself (`gemma_steer_1211`); offline, the plain wording picked YES on the starter 3 of 3 and never pressed SELECT.

### Press record (learned passively)

Every press goes through `act._Act.press`, which classifies what it did from the screen before and after it: moved, bumped or changed place on a world screen; opened, typed, moved the cursor, closed, changed screen or nothing on a menu; showed a text or nothing on a text box. A menu is named by its whole screen text with the cursor hidden and digits dropped (`player/menus.py`), so a cursor move is not a new menu. An A on a menu row and a B on a menu record their outcome (`opened m2`, `back to m1`, ...). It is all logged to `runs/NAME/menus.jsonl` and kept on `Sensed.menus`; the state does not show it. A menu map in the state was tried and dropped: it pulled gemma4 off FIGHT into ITEM and RUN mid-battle (1 of 3 rival battles ended in 15 decisions, against 3 of 3); replayed without it, FIGHT 12 of 12. An `explore` for menus was built too and never called in 6 runs, so it was dropped.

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
| 12-11 | `ins_1..3` (house save, 30) | `--instructions` with the example briefing (`dfaf048`) | Starter 0 of 3: "Oak gives you…" read as Oak being in the house; two runs climbed the stairs and kept walking on the old room's map |
| 12-11 | `bat0_1..3` (battle save, 15) | baseline for battles | Battle ended 3 of 3 (13, 14, 13); only FIGHT, SCRATCH, GROWL picked |
| 12-11 | `mh_1..3`, `bat1_1..3` | a menu map in the state and `explore` on menus | House: starter 14, 12, 10. Battle ended only 1 of 3: the menu map drew the model into ITEM and RUN. `explore` on menus never called. Both dropped |
| 12-11 | `ph_1..3`, `bat2_1..3` | the press record, passive only (`3f26f34`) | House: starter 16, 10, 10; one run on Route 1 at 25. **Battle ended 3 of 3 (9, 15, 11), then Route 1 in 2 of 3** |

Milestones reached so far (§9): M0 and **M1** from boot; the first battle won; Route 1 reached. **M2 (Route 1 y ≤ 12 or Viridian) not yet**: the lowest Route 1 `y` so far is 28.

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

**What the model acts on.** About one action per decision. `explore` and `pick` carry the run; `use` on a named mark gets the starter. `go`, `recall` and explore's `side` were never used in any run. The progress tally is in almost every prompt, "Seen before" in 10–20%, and after a "Seen before" the model switches to a different action about 60% of the time.

**What worked: correcting facts at their source.** Every lasting gain came from making a measured fact true or fuller, with no new instruction to the model:
- a spot where A found nothing stopped being marked untried (the model had gone back to such marks up to 20 times);
- explore takes the nearest untried edge (it had walked 20 steps south past an edge 5 steps away);
- repeated text rows were dropped, so the line about the three balls in the lab stopped falling out of the window.

**What did not work: lines that suggest what to try.** The ledger's "left to try" text alone changed nothing offline (0 of 12). A menu map listing other rows pulled the model off FIGHT mid-battle; without it, FIGHT 12 of 12 in replay. Briefings and over-specific steering are read literally by a 4B model: "select" became the SELECT button, "Oak gives you your first Pokémon" sent it looking for Oak at home, "answer NO" made it decline the starter.

**Passive learning.** The press record logged 1,316 presses in the 6 current runs: on walk screens 664 moved, 99 bumped, 9 changed place; on text boxes 268 moved the text on; on menus 46 cursor moves, 28 opened another menu, 50 showed a text. Nothing reads it yet: it is the ground truth a later step (a learned control profile, a menu's known outcomes on the result line) can use without adding prompt text.

**Observations on current behaviour.**
- The agent now fails mostly from false or missing facts, not from bad choices on true ones: the briefed runs that climbed the stairs walked for 29 decisions on the old room's map.
- It does what the state's words say, literally. Plain facts help; anything phrased as a suggestion becomes the action.
- It uses the simplest verb that fits and almost never uses optional arguments.
- After the rival battle it heads out of the lab and into town on its own, and reaches Route 1 in some runs.

## 13. Current gaps

| Gap | Kind | Evidence |
|---|---|---|
| A change of place can go unnoticed (stairs), leaving a stale map; `walk_to` then repeats on it with no warning | harness | `ins_2`, `ins_3`: 29 decisions of `walk_to` without moving |
| Route 1 → Viridian (M2): no run gets far up Route 1 | unknown yet | lowest Route 1 `y` 28 (`bat2`), 33 (`ph_3`) |
| Briefings hurt gemma4 (0–1 of 3 starters) | prompting / model | `w_steer`, `w_sys_mark`, `ins` |
| The game notes tell the model to pick the row "RED" at name entry; it picked it 8 times in a row when that did nothing | prompting | `gemma_steer2_1211` decisions 23–32 |
| `go`, `recall` and explore's `side` are never used but cost prompt text | prompting | 0 uses in all runs |
| The press record is not used by anything yet | harness | §12 |
| No scorer script; each check is scored by hand from `truth.jsonl` | evaluation | §9 |
| Battles only use FIGHT; no items or switching | model / not needed yet | `bat0`, `bat2` |
| `torch` is needed at run time but missing from `pyproject.toml` (only in `requirements.txt`) | packaging | installs with `pip install -e .` alone crash at the first decision |

## 14. Open questions

- **Generality:** Pokémon Red is in every model's training data. A second, unfamiliar game is the real test of the generic core.
- **Small local model vs hosted:** gemma4 e4b now reaches M1 reliably from the house save; whether it can reach M2 under the one-brain contract is open.
- **Briefing a small model:** is there a briefing form gemma4 does not take literally (facts only, no goals), or is the briefing a feature for stronger models?
