# Avatar

A local Pokémon Red agent. Each decision, `player/` shows a small model a card of options built from the screen, the model picks one, and the keys are pressed in the emulator. No cloud calls; RAM is read only by the checks (`scripts/truth_pokered.py`), never by `player/`.

- `player/` the decide/act/run loop (`player/run.py`, `player/decide.py`).
- `agent/` the kept helpers: `memory.py` (Looks), `observer.py`, `track.py` (Odometer), `env_pyboy.py`, `brief.py`, `model.py`.
- `bench/` scenario bench (`python -m bench.run`), local models only.
- `scripts/` `run_agent.py` (run + `truth.jsonl` + checkpoints), `watch_run.py` (live viewer), `audit_memory.py`, `check_cards.py`.
- Spec: [docs/spec.md](docs/spec.md).

## Run

```powershell
python scripts/run_agent.py --boot --run my_run --decisions 50
python scripts/watch_run.py        # read-only viewer at http://127.0.0.1:8765
```

The ROM is read from `Rom/` (or `POKERED_ROM`); runs go to `runs/` (or `AVATAR_RUNS`).

## Verify

```powershell
python -m pytest -q
```

See [docs/testing.md](docs/testing.md).
