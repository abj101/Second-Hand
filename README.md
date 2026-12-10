# Second Hand

An agent that plays Pokémon Red from the screen alone. It sees pixels, decides with a language model, and presses buttons in the [PyBoy](https://github.com/Baekalfen/PyBoy) emulator. RAM is read only to score runs, never to play. It runs on a small local model (`gemma4:e4b` via Ollama) or on any hosted model with an OpenAI-compatible API: OpenAI, Anthropic, Gemini, DeepSeek, OpenRouter, Groq, or your own server.

## How it works

One decision at a time (`player/run.py`):

1. **Observe.** Wait for the screen to settle and cut it into a 10×9 grid of 16 px cells. Text boxes and menus are found by their borders.
2. **Remember.** Update the map, the people and things seen, the game text read, and the open leads.
3. **Offer.** Code writes a short situation text and up to 16 numbered options: walk to an exit, talk to a person, explore, pick a menu row, press a button.
4. **Decide.** The model replies with strict JSON naming one option. It never presses keys itself.
5. **Act.** Code carries the option out (path-finding, key presses, reading text) and stops on anything new: arrival, a wall, text, a battle.

The rules behind it:

- **Only measured facts become options.** An exit exists because a press crossed a scene cut there; a wall because a press was blocked.
- **Ask the model once, read with code after.** A new font glyph or screen layout is named by one model call, then recognised by code.
- **Generic.** No Pokémon tables, map data or RAM in play. Everything is learned from pixels, presses and game text.

Every model call goes through `ask()` in `agent/model.py` and is logged to `calls.jsonl`.

## Setup

Three steps: add the ROM, pick a model, then install with Docker or locally.

### 1. Add the ROM

The game is not included. You need your own legally obtained copy of **Pokémon Red (English, Game Boy, `.gb`)**.

1. Make a folder named `Rom` at the repo root (next to this README).
2. Put the ROM in it, for example `Rom/Pokemon Red.gb`. Any name ending in `.gb` works; if there are several, the first in alphabetical order is used.
3. Or keep it anywhere and set `POKERED_ROM` to its full path (local runs only; Docker always reads `Rom/`).

`Rom/`, ROMs and save states are gitignored, so they never get committed, and Docker reads the ROM from your checkout without copying it into the image.

### 2. Pick a model

Copy the settings template; it is gitignored, so your keys stay on your machine:

```bash
cp .env.example .env
```

Then choose one row, fill in its key in `.env`, and pass its tag with `--model`:

| model | key in `.env` | `--model` example |
|---|---|---|
| Ollama, local (default) | none: install [Ollama](https://ollama.com), then `ollama pull gemma4:e4b-it-q4_K_M` | none, or any Ollama tag |
| OpenAI | `OPENAI_API_KEY` | `openai/gpt-4o-mini` |
| Anthropic | `ANTHROPIC_API_KEY` | `anthropic/<model>` |
| Google Gemini | `GEMINI_API_KEY` | `gemini/<model>` |
| DeepSeek | `DEEPSEEK_API_KEY` | `deepseek-flash` or `deepseek/<model>` |
| OpenRouter | `OPENROUTER_API_KEY` | `openrouter/<vendor>/<model>` |
| Groq | `GROQ_API_KEY` | `groq/<model>` |
| Any other OpenAI-compatible server (LM Studio, vLLM, Together, ...) | `OPENAI_COMPAT_BASE_URL` (e.g. `http://localhost:1234/v1`) and, if it needs one, `OPENAI_COMPAT_API_KEY` | `compat/<model>` |

The part after the first `/` is sent to the provider as the model name, so use the name from that provider's model list. A model that can read images works best, since some calls send screenshots. The provider table is `PROVIDERS` in `agent/model.py`; adding a provider is one line there.

Docker reads `.env` by itself. For a local run, load it into your shell first:

```bash
set -a; . ./.env; set +a                     # bash / zsh
```

```powershell
Get-Content .env | Where-Object { $_ -match '^\w+=.' } | ForEach-Object { $k, $v = $_ -split '=', 2; Set-Item "env:$k" $v }
```

### Docker (recommended)

Needs only Docker. Your checkout is mounted at `/app`, so code edits apply without a rebuild.

```bash
docker compose build
docker compose up -d viewer                     # live viewer at http://localhost:8765
docker compose run --rm agent python scripts/run_agent.py --boot --run my_run --decisions 50
docker compose run --rm test                    # the test suite
docker compose run --rm agent bash              # a dev shell
```

The container reaches Ollama on your machine at `host.docker.internal:11434`; set `DOCKER_OLLAMA_URL` to use another server. On Linux, build once with `HOST_UID=$(id -u) HOST_GID=$(id -g) docker compose build` so files in `runs/` belong to you. VS Code can "Reopen in Container" (`.devcontainer/`).

### Local

Python 3.11+.

```bash
python -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt -e ".[dev]"
```

## Run

```bash
python scripts/watch_run.py                                          # live viewer, http://127.0.0.1:8765
python scripts/run_agent.py --boot --run my_run --decisions 50       # play from a fresh boot
python scripts/run_agent.py --boot --run my_run --live               # also open the emulator window
python scripts/run_agent.py --state some.state --run my_run          # start from a saved state
python scripts/run_agent.py --boot --run my_run --model openai/gpt-4o-mini   # a hosted model
```

Run these from the repo root, where `Rom/` and `runs/` are looked up.

Each run writes to `runs/<name>/`: `trace.jsonl` (one row per decision), `presses.jsonl`, `calls.jsonl`, `frames/` and `memory/`. The viewer follows whichever run changed last.

## Repo layout

| folder | what |
|---|---|
| `player/` | the agent: see, decide, act, remember (`player/run.py` is the loop) |
| `agent/` | emulator wrapper (PyBoy), model clients, screen odometer |
| `bench/` | saved game states with pass/fail checks, for repeatable tests |
| `scripts/` | runner, live viewer, offline experiments and checks |
| `tests/` | the test suite |
| `docs/` | spec, testing rules and design decisions |

## Tests

```bash
python -m pytest
```

Runs in parallel (`-n auto` is the default). Tests that need the ROM or past runs skip themselves when those are missing, as in CI. Rules for new tests are in [docs/testing.md](docs/testing.md): hermetic, fast, named for the behaviour they check.

## Contributing

1. Branch from `main`.
2. Every change ships with tests that follow [docs/testing.md](docs/testing.md); `python -m pytest` must pass.
3. Keep changes small and generic: no game-specific tables or RAM reads in the agent.
4. Never commit a ROM, a save state, a `.env` or an API key; keys are read only from environment variables. `.gitignore` covers them; check `git status` before you commit.
5. Open a pull request describing what changed and how you checked it. CI runs the suite on Linux and Windows.

## License

[MIT](LICENSE). Pokémon is a trademark of Nintendo, Game Freak and Creatures; this project ships no game data.
