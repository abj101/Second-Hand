"""One boot seed for the leader's end-of-packet live check: `python scripts/boot_stall.py <tag> [decisions=300]`.
Stops early (exit 3) when no new ladder rung has been reached for 100 decisions. Score: `python scripts/ladder.py score --runs runs/v3_ladder_<tag>_s1`."""
import json, os, sys, threading, time
sys.path.insert(0, '.')
from scripts.ladder import run_seed, first_steps, folder_of
from player import run

TAG, N, STALL = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 300, 100


def watch():
    f = folder_of(TAG, 1)
    while True:
        time.sleep(30)
        p = f / 'truth.jsonl'
        rows = p.read_text(encoding='utf-8').splitlines() if p.exists() else []
        if not rows: continue
        now, first = json.loads(rows[-1])['step'], first_steps(f)
        if now - max(first.values(), default=0) >= STALL:
            print(f'STALL stop at {now}: rungs {first}', flush=True); os._exit(3)


threading.Thread(target=watch, daemon=True).start()
run_seed(TAG, 1, N, run.MODEL, 'seed 1 (1/1): ')
