# Second Hand

An agent harness that enables multi-modal models to play video games.

It plays **Game Boy games** through the built-in [PyBoy](https://github.com/Baekalfen/PyBoy) emulator, or a game running in **any window** on Windows (see [Other games](#other-games)). It is developed on **Pokémon Red** and runs on a small local model (Ollama) or any hosted model.

## Quick start

You need Python 3.11+ (or Docker) and your own Game Boy ROM.

```bash
git clone https://github.com/abj101/Second-Hand.git
cd Second-Hand
python -m venv .venv
. .venv/bin/activate                 # Windows: .venv\Scripts\activate
pip install -r requirements.txt -e ".[dev]"

mkdir Rom                            # put your .gb file in Rom/
ollama pull gemma4:e4b-it-q4_K_M     # the default local model (https://ollama.com)

python scripts/watch_run.py &        # live viewer at http://127.0.0.1:8765
python -m player.run --boot --run first_run --decisions 50
```

Open http://127.0.0.1:8765 to watch it play: the screen, each decision and why, the buttons pressed and the map it builds.

## Choose a model

Copy the template and add a key (`.env` is gitignored):

```bash
cp .env.example .env
```

| Provider | Key in `.env` | `--model` |
|---|---|---|
| Ollama (local, default) | none | omit, or any Ollama tag |
| OpenAI | `OPENAI_API_KEY` | `openai/gpt-4o-mini` |
| Anthropic | `ANTHROPIC_API_KEY` | `anthropic/<model>` |
| Gemini | `GEMINI_API_KEY` | `gemini/<model>` |
| DeepSeek | `DEEPSEEK_API_KEY` | `deepseek/<model>` |
| OpenRouter | `OPENROUTER_API_KEY` | `openrouter/<vendor>/<model>` |
| Groq | `GROQ_API_KEY` | `groq/<model>` |
| Any OpenAI-compatible server | `OPENAI_COMPAT_BASE_URL` (+ `OPENAI_COMPAT_API_KEY`) | `compat/<model>` |

Load `.env` before a local run (Docker does it for you):

```bash
set -a; . ./.env; set +a
```
```powershell
Get-Content .env | ? { $_ -match '^\w+=.' } | % { $k, $v = $_ -split '=', 2; Set-Item "env:$k" $v }
```

Models that read images work best. Adding a provider is one line in `PROVIDERS` in `agent/model.py`.

## Run

```bash
python -m player.run --boot --run NAME                     # start from power-on
python -m player.run --state saved.state --run NAME        # start from a save state
```

| Flag | What it does |
|---|---|
| `--run NAME` | output folder `runs/NAME/` (required) |
| `--decisions N` | stop after N decisions (default 100) |
| `--model TAG` | model to use (table above) |
| `--live` | real-time emulator, streamed to the viewer |
| `--game "Name"` | tell the model which game it is playing |
| `--goal "..."` | a goal to work toward (default: make progress) |
| `--steer "..."` | an instruction the agent must follow, e.g. `--steer "Do not nickname your Pokémon."` (repeatable) |
| `--instructions FILE` | a briefing for the whole run: what you want, facts, what each control does (example: `docs/instruction.example.txt`) |

Run from the repo root. Each run writes `runs/NAME/`: `trace.jsonl` (decisions), `calls.jsonl` (every model call), `presses.jsonl`, `frames/` and `memory/`. A `--boot` run deletes its folder first, so it never reuses an earlier run's memory.

**Steering a running agent:** write instructions into `runs/NAME/steer.txt`, one per line (lines starting with `#` are ignored). The agent reads the file before every decision and shows the lines at the top of its state as instructions it must follow, ahead of its own goal. The live viewer has a text box that adds a line for you. Keep instructions plain: a small model takes the words literally.

For Pokémon Red, `python scripts/run_agent.py` takes the same flags and also logs the game's real state (from RAM) next to each decision, to score runs. The agent itself never sees it.

## Other games

**Another Game Boy game:** put its ROM in `Rom/` (or set `POKERED_ROM=/path/to/game.gb`) and pass `--game "Its Name"`. The screen reading assumes a top-down, tile-based game with the player in the middle of the screen, like Pokémon. Other layouts need work in `player/senses.py`.

**A game in a window (other emulators, PC games; Windows):** start the game, then point the agent at its window by a piece of its title:

```bash
python -m player.run --window "mGBA" --mute --run my_run --game "Pokemon Red"
```

- **Keys.** The default map is mGBA's (arrows, `A=x`, `B=z`, `START=enter`, `SELECT=backspace`). Change any button with `--keys "A=a,B=s"`. Key names are letters, digits, `up down left right enter backspace space tab esc shift ctrl alt`.
- **Input.** Keys are posted to the window, so the game plays in the background and never takes focus. A game that ignores those (most DirectInput or raw-input PC games) needs `--input focus`, which types as a real keyboard and brings the game to the front before every press.
- **Screen.** The window is read even when other windows cover it (minimised does not work), and scaled to 160x144 with nearest-neighbour. Set the emulator to a whole-number scale (2x, 3x, ...). If the window shows a border or a menu bar inside the game area, cut it with `--crop x,y,w,h`. `python -m agent.env_window "mGBA"` saves `window.png` (the window) and `window_160.png` (what the agent sees) so you can pick the numbers.
- **Sound.** `--mute` mutes the game for the run (only that window's program, as the Windows volume mixer would) and gives the sound back at the end.
- **Live view.** The window is captured at the game's frame rate for the whole run, also while the model is thinking, and the viewer always shows the newest frame as it was captured.
- **Limits.** `--state` and `--live` are PyBoy-only. `--boot` presses START and A until the first text box. The screen reading is the Game Boy one, so it expects a 160x144 top-down game.

The agent talks to the game through one small object (`screenshot`, `press`, `tick`, `listen`). `PyBoyEnv` in `agent/env_pyboy.py` and `WindowEnv` in `agent/env_window.py` are the two versions, and another one (another OS, another input path) only has to provide those four methods.

## Docker

```bash
cp .env.example .env
docker compose build
docker compose up -d viewer                                   # http://localhost:8765
docker compose run --rm agent python -m player.run --boot --run NAME
docker compose run --rm test
```

Your checkout is mounted, so edits apply without a rebuild. The container uses Ollama on your machine (`host.docker.internal:11434`; override with `DOCKER_OLLAMA_URL`). On Linux, build with `HOST_UID=$(id -u) HOST_GID=$(id -g) docker compose build`.

## How it works

Every decision is one loop in `player/run.py`:

1. **See:** wait for the screen to settle, cut it into 16 px cells, find text boxes and menus by their borders, read the text.
2. **Remember:** update the map (places, walls, ways out, what is left to try), the people and things seen, the game's words, and what each press did.
3. **State:** code writes what it measured as text: the kind of screen, where the player is, the map, what the game said, what the last actions got, and any instructions from you.
4. **Decide:** one model call sees that text and the screen and replies in strict JSON with a short list of actions (`walk_to`, `explore`, `use`, `pick`, `type`, `confirm`, `back`, ...: only the actions the screen offers).
5. **Act:** code walks the path or presses the keys, and stops as soon as something new happens.

Two rules keep it honest. Code reports only what it measured: an exit exists because the player crossed it, a wall because a press bumped. And the model is asked once: a new letter or screen layout is named by one call, then recognised by code. The details, the progress so far and the open gaps are in [docs/spec.md](docs/spec.md).

## Troubleshooting

- **`Set POKERED_ROM or place a .gb ROM in Rom/`**: no ROM found. Put a `.gb` file in `Rom/` at the repo root.
- **`refusing to start: ... GPU memory is already in use`**: another model is loaded on your GPU. Free it, or use a hosted `--model`.
- **Ollama errors**: check that Ollama is running and `ollama list` shows the model.

## Repo layout

| Folder | Contents |
|---|---|
| `player/` | the agent: see, remember, decide, act |
| `agent/` | emulator wrapper, model clients |
| `bench/` | saved states with pass/fail checks |
| `scripts/` | runner, live viewer, evaluation tools |
| `tests/` | test suite (`python -m pytest`; ROM-dependent tests skip themselves) |
| `docs/` | spec (design, progress, gaps), testing rules, an example briefing |

## Contributing

Pull requests are welcome. Keep the agent generic (no game-specific tables or memory reads), add tests that follow [docs/testing.md](docs/testing.md), and make sure `python -m pytest` passes. Never commit ROMs, save states or `.env`.

## License

[MIT](LICENSE). Pokémon is a trademark of Nintendo, Game Freak and Creatures. This project ships no game data.
