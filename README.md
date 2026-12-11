# Second Hand

An AI agent that plays video games from the screen alone: it looks at pixels, asks a language model what to do, and presses buttons. No game data, no map tables, no memory reading.

It plays **Game Boy games** through the [PyBoy](https://github.com/Baekalfen/PyBoy) emulator and is developed on **Pokémon Red**. It runs on a small local model (Ollama) or any hosted model.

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
| `--free` | the model plans a list of actions (walk to, use, pick, type) instead of choosing one option |

Run from the repo root. Each run writes `runs/NAME/`: `trace.jsonl` (decisions), `calls.jsonl` (every model call), `presses.jsonl`, `frames/` and `memory/`.

For Pokémon Red, `python scripts/run_agent.py` takes the same flags and also logs the game's real state (from RAM) next to each decision, to score runs. The agent itself never sees it.

## Other games

**Another Game Boy game:** put its ROM in `Rom/` (or set `POKERED_ROM=/path/to/game.gb`) and pass `--game "Its Name"`. The screen reading assumes a top-down, tile-based game with the player in the middle of the screen, like Pokémon. Other layouts need work in `player/senses.py`.

**A game in a window (PC games, other emulators):** not supported yet. The agent talks to the game through one small object, so a window adapter is a self-contained addition:

```python
class Env:
    def screenshot(self) -> PIL.Image.Image: ...     # the current frame
    def press(self, key: str, frames: int = 8): ...   # "UP" "DOWN" "LEFT" "RIGHT" "A" "B" "START" "SELECT"
    def tick(self, frames: int = 1): ...              # let time pass
    def listen(self, fn): ...                         # call fn(image, seq) on every new frame
```

`PyBoyEnv` in `agent/env_pyboy.py` is the reference version.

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

1. **See:** wait for the screen to settle, cut it into 16 px cells, find text boxes and menus by their borders.
2. **Remember:** update the map, people and things seen, the text read and the open leads.
3. **Offer:** code writes the situation and a numbered list of things it *knows* can be done: walk to an exit, talk to someone, pick a menu row.
4. **Decide:** the model answers in strict JSON. It never presses keys itself.
5. **Act:** code walks the path or presses the keys, and stops as soon as something new happens.

Two rules keep it honest. Only measured facts become options: an exit exists because the player crossed it, and a wall because a press was blocked. And the model is asked once: a new letter or screen layout is named by one call, then recognised by code.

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
| `docs/` | spec and testing rules |

## Contributing

Pull requests are welcome. Keep the agent generic (no game-specific tables or memory reads), add tests that follow [docs/testing.md](docs/testing.md), and make sure `python -m pytest` passes. Never commit ROMs, save states or `.env`.

## License

[MIT](LICENSE). Pokémon is a trademark of Nintendo, Game Freak and Creatures. This project ships no game data.
