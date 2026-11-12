"""Fakes for tests/player: no agent.world. FakeEnv is a RAM-driven emulator stand-in, StubModel returns queued replies."""
from collections import deque
from typing import Any

import numpy as np
from PIL import Image

WORLD = np.random.default_rng(3).integers(0, 256, (144 + 16, 160 + 16, 3), dtype=np.uint8)  # a noise world; a frame is a 160 x 144 window of it
NOISE = Image.fromarray(WORLD[:144, :160])


def window(dx=0, dy=0) -> Image.Image: return Image.fromarray(WORLD[dy:dy + 144, dx:dx + 160])


class FakeEnv:
    """Pokemon-like: RIGHT adds one to the RAM x; save/load round-trip x through a file."""
    def __init__(self): self._frame_seq, self._listeners, self.x = 0, [], 0
    def listen(self, fn): self._listeners.append(fn)
    def close(self): pass
    def save(self, path): open(path, "w").write(str(self.x))
    def load(self, path):
        self.x = int(open(path).read())
        for fn in self._listeners: fn(None, self._frame_seq)
    def screenshot(self): return NOISE
    def tick(self, frames=1):
        for _ in range(frames):
            self._frame_seq += 1
            for fn in self._listeners: fn(NOISE, self._frame_seq)
    def press(self, key, frames=8, on_frame=None):
        self.x += key == "RIGHT"; self.tick(frames + 8)
    def ram(self, addr): return {0xD35E: 1, 0xD361: 3, 0xD362: self.x}.get(addr, 0)


class StubModel:
    def __init__(self, replies: list[Any]) -> None: self._replies, self.calls = deque(replies), 0
    def ask(self, *args, **kwargs) -> Any:
        self.calls += 1; return self._replies.popleft()
