"""Offline corpus: recorded runs as a source of frames, presses and RAM truth for every v2 gate. No model, no network.

`steps` reads the recorded frames. `presses` re-emulates: it loads each 5-step checkpoint, replays the recorded keys at the
recorded frame offsets and yields every press with the frames around it. Run folders are read-only.
This is the only `player/` module that reads RAM (scoring only).
"""
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from agent.env_pyboy import PyBoyEnv
from agent.observer import _blank, wait_settled
from PIL import Image
from scripts.truth_pokered import MAP_NAMES, read, world  # noqa: F401  (MAP_NAMES and world: used by player.map's scoring)

RUNS = Path(os.getenv("AVATAR_RUNS", "runs"))
CORPUS = ("m1_r17_boot", "m1_r29_memory", "m1_r34_route", "m1_r35_heading",
          "m1_r36_boot", "m1_r37_boot", "m1_r38_boot", "m1_r39_boot")
OUTDOOR = ("m1_r29_memory", "m1_r34_route", "m1_r35_heading", "m1_r39_boot")
PRESS_FRAMES = 16  # agent.skills.Ctx.move_frames, also stored as "move_frames" in every harness.json


@dataclass
class Press:
    run: str; step: int; key: str
    before: Image.Image; after: Image.Image
    frames: list[Image.Image]  # every emulated frame of this press, in order (the press itself, then the settle)
    blank_seen: bool; scroll: tuple[int, int]
    ram_before: dict; ram_after: dict
    window: str = "faithful"  # "faithful" | "diverged": did this 5-step window end at truth.jsonl's position (D5)
    resync: bool = False  # first press after a checkpoint load that follows a diverged window: do not join walks across it
    idle: list = field(default_factory=list)  # frames of the idle ticks run before this press (scripted walks happen here); in order: idle, then frames[:held]
    held: int = 0  # frames of `frames` not run again by the next press's idle ticks: the press itself, or all of them when nothing replays the settle


_DONE: dict[str, dict] = {}


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.open(encoding="utf-8")] if path.exists() else []


def steps(run: str) -> Iterator[tuple[int, Image.Image, dict]]:
    root = RUNS / run
    truth = {row["step"]: row for row in _rows(root / "truth.jsonl")}
    for png in sorted((root / "frames").glob("??????.png")):
        if int(png.stem) in truth: yield int(png.stem), Image.open(png).convert("RGB"), truth[int(png.stem)]


def _here(ram: dict) -> tuple:
    return ram["map"], ram["x"], ram["y"]


def _press(run, step, key, env, seq, sink, scratch):
    """Idle to the recorded frame offset (`seq`: the odometer's frame sequence when the live agent pressed), press, settle.
    With an offset the settle runs on a copy of the emulator state, so the next press meets the game exactly as the live
    one did (NPC movement follows the frame count); without one (old runs) the settle is real and the next press waits for it."""
    sink["frames"] = idle = []
    if seq is None: wait_settled(env)
    else: env.tick(max(0, seq - sink["seq"]))
    ram_before, before = read(env), env.screenshot()
    sink["frames"] = taken = []
    env.press(key, PRESS_FRAMES)
    blank, now, held = any(_blank(f) for f in taken), sink["seq"], len(taken)
    if seq is not None: env.save(scratch)
    settle = wait_settled(env)
    press = Press(run, step, key, before, settle.frame, taken, blank or settle.blank_seen, settle.scroll, ram_before, read(env), idle=idle, held=held if seq is not None else len(taken))
    if seq is not None: env.load(scratch); env._frame_seq = sink["seq"] = now
    return press


def window_presses(run, env, folder, ref, steps_, rows, timed, sink, scratch):
    """Load one checkpoint and replay its steps with one timing; returns the presses (window tag not yet set)."""
    env.load(str(folder / "pyboy.state"))
    if ref is not None: env._frame_seq = sink["seq"] = ref  # PyBoyEnv has no public seq setter
    out = []
    for s in steps_:
        row = rows[s]
        seqs = row.get("seqs") if timed and len(row.get("seqs") or ()) == len(row["keys"]) else [None] * len(row["keys"])
        out += [_press(run, s, key, env, seq, sink, scratch) for key, seq in zip(row["keys"], seqs)]
    if out: out[-1].held = len(out[-1].frames)  # nothing replays the last settle
    return out


def _attempt(run, make_env, folder, ref, window, presses, timed, scratch):
    """One window, one timing, in a PyBoy instance of its own: nothing an earlier window or attempt did can leak into this one."""
    env = make_env(); sink = {"seq": 0, "frames": []}
    env.listen(lambda frame, seq: (sink.update(seq=seq), frame is not None and sink["frames"].append(frame)))
    try:
        kept = window_presses(run, env, folder, ref, window, presses, timed, sink, scratch)
        return kept, _here(read(env))
    finally: env.close()


def _replay(run: str, make_env=PyBoyEnv) -> Iterator[Press]:
    root = RUNS / run
    presses = {row["step"]: row for row in _rows(root / "presses.jsonl")}
    truth = {row["step"]: row for row in _rows(root / "truth.jsonl")}
    marks = sorted(int(p.name) for p in (root / "checkpoint").glob("??????") if p.name.isdigit() and (p / "pyboy.state").exists())
    stats = {"windows": 0, "dropped": 0, "steps_kept": 0}
    scratch = str(Path(tempfile.mkdtemp()) / "settle.state")
    behind = False  # the previous window diverged
    try:
        for i, mark in enumerate(marks):
            last = marks[i + 1] if i + 1 < len(marks) else max(presses, default=mark)
            window = [s for s in range(mark + 1, last + 1) if presses.get(s, {}).get("keys")]
            if not window: continue
            folder = root / "checkpoint" / f"{mark:06d}"
            ref = (json.loads((folder / "harness.json").read_text(encoding="utf-8")).get("runtime") or {}).get("state_frame_seq")
            stats["windows"] += 1
            want = truth.get(last + 1)  # the row read at the start of the next step
            # Two timings, first match wins: at the recorded frame offsets (the odometer that recorded them can lag the emulator),
            # then settle-and-press. A window neither reproduces is yielded as "diverged" (D5): still scored against its own RAM.
            for timed in ((True, False) if ref is not None else (False,)):
                kept, end = _attempt(run, make_env, folder, ref, window, presses, timed, scratch)
                faithful = want is None or end == _here(want)
                if faithful: break
            tag = "faithful" if faithful else "diverged"
            stats["dropped"] += not faithful; stats["steps_kept"] += faithful * len(window)
            for press in kept: press.window = tag
            kept[0].resync = behind  # every checkpoint load starts from the recorded state, so a diverged window before it breaks the walk
            behind = not faithful
            yield from kept
        _DONE[run] = stats
    finally:
        shutil.rmtree(Path(scratch).parent, ignore_errors=True)


def presses(run: str, make_env=PyBoyEnv) -> Iterator[Press]:
    """Every recorded press of `run`, re-emulated and tagged by whether its window ends at truth.jsonl's position. `make_env`: builds a fresh emulator per window attempt (a fake for tests)."""
    return _replay(run, make_env)


def divergence(run: str, make_env=PyBoyEnv) -> dict:
    """{"windows", "dropped" (diverged windows: information only), "steps_kept"}; runs the replay if this process has not yet."""
    if run not in _DONE:
        for _ in presses(run, make_env): pass
    return _DONE[run]
