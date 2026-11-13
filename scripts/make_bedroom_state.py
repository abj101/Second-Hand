"""One-off: the bench state at the first world screen. Checkpoint 25 of v3_ladder_fixm_s1 plus that run's presses 26-28 (the end of name entry); saved to runs/bench_states/first_world.state."""
import json
from pathlib import Path

from agent.env_pyboy import PyBoyEnv
from agent.observer import wait_settled
from player.run import runs_dir
from player.senses import layout
from scripts.truth_pokered import read

run = runs_dir() / "v3_ladder_fixm_s1"; out = runs_dir() / "bench_states" / "first_world.state"; out.parent.mkdir(exist_ok=True)
presses = {r["step"]: r["keys"] for r in map(json.loads, (run / "presses.jsonl").read_text(encoding="utf-8").splitlines())}
env = PyBoyEnv(state=str(run / "checkpoint/000025/pyboy.state"))
for step in range(26, 29):
    for k in presses[step]: env.press(k); wait_settled(env)
    wait_settled(env)
env.tick(240); wait_settled(env)
t = read(env); print(t["map"], t["map_h"], t["text_box"], layout(env.screenshot()))
print(t["screen_text"][:120])
assert t["map_h"] > 0 and not t["text_box"], "not at the first world screen"
env.save(str(out)); env.close(); print("saved", out)
