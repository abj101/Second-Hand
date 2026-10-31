from __future__ import annotations

import io
import os
import queue
import struct
import threading
import time
import uuid
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image
from pyboy import PyBoy

_INPUTS = ("UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START", "SELECT")


def find_rom() -> str:
    if rom := os.getenv("POKERED_ROM"): return rom
    roms = sorted(Path("Rom").glob("*.gb"))
    if not roms:
        raise FileNotFoundError("Set POKERED_ROM or place a .gb ROM in Rom/")
    return str(roms[0])


@dataclass(frozen=True)
class FrameSnapshot:
    generation: str
    frame_seq: int
    captured_monotonic: float
    image: Image.Image


@dataclass(frozen=True)
class FrameBatch:
    frames: tuple[FrameSnapshot, ...]
    latest: FrameSnapshot
    dropped: bool


@dataclass(frozen=True)
class RamSnapshot:
    frame: FrameSnapshot
    values: dict[int, int]


@dataclass(frozen=True)
class SavedState:
    frame: FrameSnapshot
    state: bytes


class LiveEnvClosed(RuntimeError):
    """The live emulator has stopped."""


class LiveEnvFailed(RuntimeError):
    """The live emulator owner failed."""


class LiveEnvBackpressure(RuntimeError):
    """The bounded live command queue is full."""


class FrameGenerationChanged(RuntimeError):
    """A frame wait crossed a state-load/session boundary."""


class PyBoyEnv:
    """Deterministic headless environment for tests, evaluations and replay."""

    name: str
    pointer = False
    frame_sink: Callable[[Image.Image], None] | None = None  # sees every emulated frame (live viewer); never feeds back into the game

    def __init__(self, rom: str | None = None, *, state: str | None = None, name: str = "pokemon_red") -> None:
        self.name = name
        self.pyboy = PyBoy(rom or find_rom(), window="null")
        self.pyboy.set_emulation_speed(0)
        self._frame_seq, self._listeners = 0, []
        if state:
            self.load(state)

    def screenshot(self) -> Image.Image:
        return self.pyboy.screen.image.convert("RGB")
    def inputs(self) -> tuple[str, ...]:
        return _INPUTS
    def listen(self, fn): self._listeners.append(fn)
    def press(self, key: str, frames: int = 8, on_frame: Callable[[Image.Image], None] | None = None) -> None:
        button = key.lower()
        if key not in _INPUTS:
            raise ValueError(f"Unsupported pad input: {key}")
        self.pyboy.button_press(button)
        try:
            for _ in range(frames):
                self._tick(on_frame)
        finally:
            self.pyboy.button_release(button)
        for _ in range(8):
            self._tick(on_frame)

    def _tick(self, on_frame=None) -> None:
        self.pyboy.tick(1); self._frame_seq += 1
        if on_frame or self.frame_sink or self._listeners:
            image = self.screenshot()
            for listener in self._listeners: listener(image, self._frame_seq)
            if on_frame: on_frame(image)
            if self.frame_sink: self.frame_sink(image)

    def click(self, at: list[float]) -> None:
        raise NotImplementedError("PyBoy has no pointer input")
    def tick(self, frames: int = 1) -> None:
        if not self.frame_sink and not self._listeners: return self.pyboy.tick(frames)
        for _ in range(frames): self._tick()
    def save(self, path: str) -> None:
        with open(path, "wb") as file:
            self.pyboy.save_state(file)

    def load(self, path: str) -> None:
        with open(path, "rb") as file:
            self.pyboy.load_state(file)
        for listener in self._listeners: listener(None, self._frame_seq)
    def ram(self, addr: int) -> int:
        return self.pyboy.memory[addr]
    def close(self) -> None:
        self.pyboy.stop(save=False)


@dataclass
class _Command:
    kind: str
    value: object
    future: Future


class _LivePyBoyEnv:
    name: str
    pointer = False

    def __init__(self, host: LivePyBoyHost) -> None:
        self._host = host
        self.name = host.name

    def inputs(self) -> tuple[str, ...]: return _INPUTS
    def listen(self, fn): self._host.listen(fn)
    def click(self, at: list[float]) -> None: raise NotImplementedError("PyBoy has no pointer input")

    def snapshot(self) -> FrameSnapshot:
        with self._host._condition:
            self._host._raise_if_unavailable()
            return _copy_frame(self._host._latest)

    def screenshot(self) -> Image.Image:
        return _copy_frame(self.snapshot()).image

    def wait_frame(self, after: FrameSnapshot, *, timeout: float) -> FrameSnapshot:
        deadline = time.monotonic() + timeout
        with self._host._condition:
            while True:
                current = self._host._latest
                if current.generation != after.generation:  # before the closed check: a load that happened is reported even if the host stopped since
                    raise FrameGenerationChanged(f"frame generation changed from {after.generation} to {current.generation}")
                self._host._raise_if_unavailable()
                if current.frame_seq > after.frame_seq:
                    return _copy_frame(current)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("no newer emulator frame before deadline")
                self._host._condition.wait(remaining)

    def frames_after(self, after: FrameSnapshot) -> FrameBatch:
        with self._host._condition:
            self._host._raise_if_unavailable()
            latest = self._host._latest
            if latest.generation != after.generation:
                return FrameBatch((), _copy_frame(latest), True)
            history = tuple(self._host._history)
            frames = tuple(frame for frame in history if frame.generation == after.generation and frame.frame_seq > after.frame_seq)
            dropped = bool(frames and frames[0].frame_seq != after.frame_seq + 1) or (not frames and latest.frame_seq > after.frame_seq)
            return FrameBatch(tuple(_copy_frame(frame) for frame in frames), _copy_frame(latest), dropped)

    def tick(self, frames: int = 1) -> None:
        if frames < 0: raise ValueError("frames must be non-negative")
        if frames == 0: return
        after = self.snapshot()
        self.wait_frame(after, timeout=max(1.0, frames / 20)) if frames == 1 else self._wait_count(after, frames)

    def _wait_count(self, after: FrameSnapshot, count: int) -> None:
        deadline = time.monotonic() + max(1.0, count / 20)
        with self._host._condition:
            while True:
                self._host._raise_if_unavailable()
                current = self._host._latest
                if current.generation != after.generation:
                    raise FrameGenerationChanged("frame generation changed while waiting")
                if current.frame_seq >= after.frame_seq + count: return
                remaining = deadline - time.monotonic()
                if remaining <= 0: raise TimeoutError("emulator did not advance enough frames")
                self._host._condition.wait(remaining)

    def press(self, key: str, frames: int = 8, on_frame: Callable[[Image.Image], None] | None = None) -> None:
        if key not in _INPUTS: raise ValueError(f"Unsupported pad input: {key}")
        if not 1 <= frames <= 600: raise ValueError("live press frames must be between 1 and 600")
        result = self._host._submit("press", (key.lower(), frames))
        for frame in result:
            if on_frame: on_frame(_copy_frame(frame).image)

    def read_ram(self, addresses: tuple[int, ...]) -> RamSnapshot:
        return self._host._submit("ram", tuple(addresses))

    def ram(self, addr: int) -> int:
        return self.read_ram((addr,)).values[addr]

    def save_snapshot(self) -> SavedState:
        return self._host._submit("save", None)

    def save(self, path: str) -> None:
        saved = self.save_snapshot()
        with open(path, "wb") as file: file.write(saved.state)

    def load(self, path: str) -> None:
        self._host._submit("load", Path(path).read_bytes())

    def close(self) -> None:
        self._host.stop()


class LivePyBoyHost:
    """Main-thread PyBoy owner. Only its facade is passed to agent workers."""

    _HISTORY = 120
    _COMMANDS = 8

    def __init__(self, rom: str | None = None, *, state: str | None = None, name: str = "pokemon_red") -> None:
        self.name = name
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("LivePyBoyHost must be constructed on the main thread")
        self._owner_thread = threading.get_ident()
        self._pyboy = PyBoy(rom or find_rom(), window="SDL2", no_input=False, sound_volume=0)  # muted; emulation unchanged
        try:
            self._pyboy.set_emulation_speed(1)
            if state:
                with open(state, "rb") as file: self._pyboy.load_state(file)
            self._generation = str(uuid.uuid4())
            self._frame_seq = 0
            image = self._capture_image()
            self._latest = FrameSnapshot(self._generation, 0, time.monotonic(), image)
            self._history: deque[FrameSnapshot] = deque(maxlen=self._HISTORY)
            self._condition = threading.Condition()
            self._commands: queue.Queue[_Command] = queue.Queue(self._COMMANDS)
            self._pending: set[Future] = set()
            self._stop = threading.Event()
            self._closed = False
            self._failure: BaseException | None = None
            self._active: tuple[_Command, str, int, list[FrameSnapshot], int] | None = None
            self._held: set[str] = set()
            self._listeners: list[Callable[[Image.Image | None, int], None]] = []
            self.env = _LivePyBoyEnv(self)
            self._event_filter = _install_live_event_filter()
        except BaseException:
            self._pyboy.stop(save=False)
            raise

    def run(self, publish: Callable[[FrameSnapshot], None]) -> None:
        if threading.get_ident() != self._owner_thread:
            raise RuntimeError("LivePyBoyHost.run must execute on its construction thread")
        try:
            while not self._stop.is_set():
                self._drain_commands()
                if self._stop.is_set(): break
                running = self._pyboy.tick(1, render=True)
                if not running:
                    self.stop()
                    break
                frame = self._record_frame()
                if self._active is not None:
                    cmd, button, held_left, images, released_left = self._active
                    images.append(frame)
                    if held_left:
                        held_left -= 1
                        if held_left == 0:
                            self._pyboy.button_release(button); self._held.discard(button)
                            released_left = 8
                        self._active = (cmd, button, held_left, images, released_left)
                    else:
                        released_left -= 1
                        self._active = (cmd, button, 0, images, released_left) if released_left else None
                        if not released_left: self._complete(cmd, tuple(images))
                publish(frame)
        except BaseException as exc:
            if not isinstance(exc, LiveEnvClosed): self._failure = exc
            raise
        finally:
            self._release_all()
            self._fail_pending()
            try:
                self._pyboy.stop(save=False)
            finally:
                self._event_filter.close()
                with self._condition:
                    self._closed = True
                    self._condition.notify_all()

    def stop(self) -> None:
        self._stop.set()
        with self._condition: self._condition.notify_all()

    def listen(self, fn) -> None:
        self._raise_if_unavailable(); self._listeners.append(fn)

    def _capture_image(self) -> Image.Image:
        return self._pyboy.screen.image.convert("RGB").copy()

    def _record_frame(self) -> FrameSnapshot:
        self._frame_seq += 1
        now = time.monotonic()
        image = self._capture_image()
        image.info.update(generation=self._generation, frame_seq=self._frame_seq, captured_monotonic=now)
        frame = FrameSnapshot(self._generation, self._frame_seq, now, image)
        for listener in self._listeners: listener(image, self._frame_seq)
        with self._condition:
            self._latest = frame
            if self._active is None: self._history.append(frame)
            self._condition.notify_all()
        return frame

    def _submit(self, kind: str, value: object):
        self._raise_if_unavailable()
        future = Future()
        cmd = _Command(kind, value, future)
        with self._condition:
            self._raise_if_unavailable()
            self._pending.add(future)
        try:
            self._commands.put_nowait(cmd)
        except queue.Full as exc:
            with self._condition: self._pending.discard(future)
            raise LiveEnvBackpressure("live command queue is full") from exc
        return future.result()

    def _drain_commands(self) -> None:
        if self._active is not None: return
        for _ in range(self._COMMANDS):
            try: cmd = self._commands.get_nowait()
            except queue.Empty: return
            try:
                if cmd.kind == "press":
                    key, frames = cmd.value
                    self._pyboy.button_press(key); self._held.add(key)
                    self._active = (cmd, key, frames, [], 0)
                    return
                if cmd.kind == "ram":
                    values = {address: self._pyboy.memory[address] for address in cmd.value}
                    self._complete(cmd, RamSnapshot(_copy_frame(self._latest), values))
                elif cmd.kind == "save":
                    buffer = io.BytesIO(); self._pyboy.save_state(buffer)
                    self._complete(cmd, SavedState(_copy_frame(self._latest), buffer.getvalue()))
                elif cmd.kind == "load":
                    self._release_all(); self._pyboy.load_state(io.BytesIO(cmd.value))
                    self._generation = str(uuid.uuid4()); self._frame_seq = 0
                    image = self._capture_image(); now = time.monotonic()
                    image.info.update(generation=self._generation, frame_seq=0, captured_monotonic=now)
                    loaded = FrameSnapshot(self._generation, 0, now, image)
                    with self._condition:
                        self._latest = loaded; self._history.clear(); self._condition.notify_all()
                    for listener in self._listeners: listener(None, 0)
                    self._complete(cmd, None)
                else: raise ValueError(f"unknown live command: {cmd.kind}")
            except BaseException as exc:
                self._complete(cmd, error=exc)

    def _complete(self, cmd: _Command, value=None, error: BaseException | None = None) -> None:
        with self._condition: self._pending.discard(cmd.future)
        if error: cmd.future.set_exception(error)
        else: cmd.future.set_result(value)

    def _fail_pending(self) -> None:
        reason = LiveEnvFailed(str(self._failure)) if self._failure else LiveEnvClosed("live PyBoy host stopped")
        with self._condition:
            pending = tuple(self._pending); self._pending.clear()
            self._condition.notify_all()
        for future in pending:
            if not future.done(): future.set_exception(reason)

    def _raise_if_unavailable(self) -> None:
        if self._failure: raise LiveEnvFailed(str(self._failure)) from self._failure
        if self._closed or self._stop.is_set(): raise LiveEnvClosed("live PyBoy host is closed")

    def _release_all(self) -> None:
        active, self._active = self._active, None
        for button in tuple(self._held):
            try: self._pyboy.button_release(button)
            except Exception: pass
        self._held.clear()
        if active and not active[0].future.done():
            error = LiveEnvFailed(str(self._failure)) if self._failure else LiveEnvClosed("live action interrupted")
            self._complete(active[0], error=error)


_W, _H = 160, 144
_FRAME = _W * _H * 3
_SLOTS = 240  # 4 s of frames: a parent this far behind loses frames, which frames_after reports as dropped
_HEAD = struct.Struct("<qqq")  # newest frame seq, its generation number, child status (0 running, 1 closed, 2 failed)
_SLOT = struct.Struct("<qqdq")  # frame seq (-1 while being written), generation number, captured monotonic, recorded during a press


def _slot_offset(seq: int) -> int: return _HEAD.size + (seq % _SLOTS) * (_SLOT.size + _FRAME)


def _write_slot(buf, seq: int, gen: int, captured: float, active: bool, pixels: bytes) -> None:
    off = _slot_offset(seq)
    _SLOT.pack_into(buf, off, -1, gen, captured, active)
    buf[off + _SLOT.size:off + _SLOT.size + _FRAME] = pixels
    _SLOT.pack_into(buf, off, seq, gen, captured, active)
    _HEAD.pack_into(buf, 0, seq, gen, 0)


def _read_slot(buf, seq: int, gen: int):
    """(pixels, captured, active) of frame seq, or None once the ring has overwritten it (checked again after the copy)."""
    off = _slot_offset(seq)
    head = _SLOT.unpack_from(buf, off)
    if head[:2] != (seq, gen): return None
    pixels = bytes(buf[off + _SLOT.size:off + _SLOT.size + _FRAME])
    return (pixels, head[2], bool(head[3])) if _SLOT.unpack_from(buf, off)[:2] == (seq, gen) else None


def _child_main(conn, shm_name: str, rom: str, state: str | None, name: str) -> None:
    """Emulator process: a LivePyBoyHost on this process's main thread, frames into shared memory, commands over the pipe."""
    from multiprocessing import shared_memory
    shm = shared_memory.SharedMemory(name=shm_name); buf = shm.buf
    try:
        host = LivePyBoyHost(rom, state=state, name=name)
    except BaseException as exc:
        conn.send(("error", RuntimeError(repr(exc)))); buf.release(); shm.close(); return
    gens: dict[str, int] = {}
    def gen() -> int: return gens.setdefault(host._generation, len(gens))
    def put(frame: FrameSnapshot, active: bool) -> None: _write_slot(buf, frame.frame_seq, gen(), frame.captured_monotonic, active, frame.image.tobytes())
    def listener(image, seq):  # inside _record_frame, before history: _active tells whether the frame belongs to a press
        if image is None: put(host._latest, False)  # a state load: the new generation's frame 0
        else: put(FrameSnapshot(host._generation, seq, image.info["captured_monotonic"], image), host._active is not None)
    sending = threading.Lock()
    def serve():
        while True:
            try: kind, value = conn.recv()
            except (EOFError, OSError): host.stop(); return
            if kind == "stop": host.stop(); return
            try:
                result = host._submit(kind, value)
                if kind == "press": reply = ("ok", (gen(), [frame.frame_seq for frame in result]))
                elif kind in ("ram", "save"): reply = ("ok", (gen(), result.frame.frame_seq, result.values if kind == "ram" else result.state))
                else: reply = ("ok", (gen(), None))
            except BaseException as exc: reply = ("error", exc)
            with sending: conn.send(reply)
    put(host._latest, False); host.listen(listener)
    threading.Thread(target=serve, name="pyboy-commands", daemon=True).start()
    with sending: conn.send(("ready", None))
    status = 1
    try: host.run(lambda frame: None)
    except KeyboardInterrupt: pass
    except BaseException: status = 2
    finally:
        seq, number, _ = _HEAD.unpack_from(buf, 0); _HEAD.pack_into(buf, 0, seq, number, status)
        buf.release(); shm.close()


class ProcessPyBoyHost:
    """LivePyBoyHost in its own process: agent CPU work shares no interpreter lock with the emulator, so it cannot delay frames.
    Same surface as LivePyBoyHost (run on the main thread, env facade, listen, stop); listeners run here, in the agent process."""

    _HISTORY = 120

    def __init__(self, rom: str | None = None, *, state: str | None = None, name: str = "pokemon_red") -> None:
        import multiprocessing as mp
        from multiprocessing import shared_memory
        self.name = name
        self._shm = shared_memory.SharedMemory(create=True, size=_HEAD.size + _SLOTS * (_SLOT.size + _FRAME))
        _HEAD.pack_into(self._shm.buf, 0, -1, -1, 0)
        ctx = mp.get_context("spawn")
        self._conn, child = ctx.Pipe()
        self._proc = ctx.Process(target=_child_main, args=(child, self._shm.name, rom or find_rom(), state, name), name="pyboy", daemon=True)
        self._proc.start(); child.close()
        try:
            if not self._conn.poll(60): raise RuntimeError("emulator process did not start")
            kind, value = self._conn.recv()
            if kind != "ready": raise value
        except BaseException:
            self._proc.terminate(); self._shm.close(); self._shm.unlink(); raise
        self._condition, self._sending = threading.Condition(), threading.Lock()
        self._history: deque[FrameSnapshot] = deque(maxlen=self._HISTORY)
        self._recent: deque[FrameSnapshot] = deque(maxlen=_SLOTS)  # every frame, press frames included, for command replies
        self._listeners: list[Callable[[Image.Image | None, int], None]] = []
        self._stop, self._closed, self._failure = threading.Event(), False, None
        seq, self._gen = _HEAD.unpack_from(self._shm.buf, 0)[:2]
        self._generation, self._seq = str(uuid.uuid4()), seq
        self._latest = self._frame_at(seq)[0]
        self._recent.append(self._latest)
        self.env = _LivePyBoyEnv(self)

    def _frame_at(self, seq: int):
        read = _read_slot(self._shm.buf, seq, self._gen)
        if read is None: return None, False
        pixels, captured, active = read
        image = Image.frombytes("RGB", (_W, _H), pixels)
        image.info.update(generation=self._generation, frame_seq=seq, captured_monotonic=captured)
        return FrameSnapshot(self._generation, seq, captured, image), active

    def run(self, publish: Callable[[FrameSnapshot], None]) -> None:
        try:
            while not self._stop.is_set():
                seq, gen, status = _HEAD.unpack_from(self._shm.buf, 0)
                if gen != self._gen:  # a state load restarted frames at 0 in a new generation
                    self._gen, self._seq, self._generation = gen, -1, str(uuid.uuid4())
                    with self._condition: self._history.clear()
                    self._recent.clear()
                    for listener in self._listeners: listener(None, 0)
                for s in range(max(self._seq + 1, seq - _SLOTS + 1), seq + 1):
                    frame, active = self._frame_at(s)
                    if frame is None: continue  # overwritten before it was read: a gap frames_after reports
                    for listener in self._listeners if s else ():
                        listener(frame.image, s)
                    with self._condition:
                        self._latest = frame; self._recent.append(frame)
                        if s and not active: self._history.append(frame)
                        self._condition.notify_all()
                    if s: publish(frame)
                self._seq = max(self._seq, seq)
                if status or not self._proc.is_alive():
                    if status != 1: self._failure = LiveEnvFailed("emulator process failed")
                    break
                time.sleep(0.002)  # polled, so frames reach the agent up to 2 ms late; a pipe wake-up if that ever matters
        finally:
            self.stop()
            if self._sending.acquire(timeout=1):
                try: self._conn.send(("stop", None))
                except (OSError, ValueError): pass
                finally: self._sending.release()
            self._proc.join(5)
            if self._proc.is_alive(): self._proc.terminate()
            with self._condition:
                self._closed = True
                self._condition.notify_all()
            self._shm.close()
            try: self._shm.unlink()
            except FileNotFoundError: pass

    def stop(self) -> None:
        self._stop.set()
        with self._condition: self._condition.notify_all()

    def listen(self, fn) -> None:
        self._raise_if_unavailable(); self._listeners.append(fn)

    def _raise_if_unavailable(self) -> None:
        if self._failure: raise LiveEnvFailed(str(self._failure)) from self._failure
        if self._closed or self._stop.is_set(): raise LiveEnvClosed("live PyBoy host is closed")

    def _submit(self, kind: str, value: object):
        self._raise_if_unavailable()
        with self._sending:
            try: self._conn.send((kind, value)); status, result = self._conn.recv()
            except (EOFError, OSError) as exc: raise LiveEnvClosed("emulator process stopped") from exc
        if status == "error": raise result
        gen, *rest = result
        if kind == "press": return tuple(f for f in (self._replied(gen, s) for s in rest[0]) if f is not None)
        if kind == "load": return None
        frame = self._replied(gen, rest[0]) or self._latest
        return RamSnapshot(_copy_frame(frame), rest[1]) if kind == "ram" else SavedState(_copy_frame(frame), rest[1])

    def _replied(self, gen: int, seq: int) -> FrameSnapshot | None:
        """The frame a command reply names, once this process has read it."""
        with self._condition:
            self._condition.wait_for(lambda: self._closed or self._gen == gen and self._latest.frame_seq >= seq, timeout=2)
            return next((f for f in reversed(self._recent) if f.frame_seq == seq and self._gen == gen), None)


def _copy_frame(frame: FrameSnapshot) -> FrameSnapshot:
    image = frame.image.copy()
    image.info.update(generation=frame.generation, frame_seq=frame.frame_seq, captured_monotonic=frame.captured_monotonic)
    return FrameSnapshot(frame.generation, frame.frame_seq, frame.captured_monotonic, image)


class _EventFilter:
    """Reversibly suppress native game/controller inputs while preserving window events."""

    def __init__(self, sdl, callback, previous_filter, previous_userdata) -> None:
        self.sdl, self.callback = sdl, callback
        self.previous_filter, self.previous_userdata = previous_filter, previous_userdata
        self.closed = False

    def close(self) -> None:
        if not self.closed:
            self.sdl.SDL_SetEventFilter(self.previous_filter, self.previous_userdata)
            self.closed = True


def _install_live_event_filter() -> _EventFilter:
    import ctypes
    import sdl2

    previous_filter = sdl2.SDL_EventFilter()
    previous_userdata = ctypes.c_void_p()
    has_previous = sdl2.SDL_GetEventFilter(ctypes.byref(previous_filter), ctypes.byref(previous_userdata))
    if has_previous:
        previous = previous_filter
    else:
        previous = ctypes.cast(ctypes.c_void_p(), sdl2.SDL_EventFilter)
    allow_keys = {sdl2.SDLK_ESCAPE, sdl2.SDLK_F11}
    filtered = {sdl2.SDL_KEYDOWN, sdl2.SDL_KEYUP, sdl2.SDL_CONTROLLERBUTTONDOWN, sdl2.SDL_CONTROLLERBUTTONUP,
                sdl2.SDL_CONTROLLERAXISMOTION, sdl2.SDL_JOYBUTTONDOWN, sdl2.SDL_JOYBUTTONUP, sdl2.SDL_JOYAXISMOTION}

    @sdl2.SDL_EventFilter
    def callback(userdata, event):
        if event.contents.type in (sdl2.SDL_KEYDOWN, sdl2.SDL_KEYUP):
            return 1 if event.contents.key.keysym.sym in allow_keys else 0
        return 0 if event.contents.type in filtered else 1

    sdl2.SDL_SetEventFilter(callback, None)
    return _EventFilter(sdl2, callback, previous, previous_userdata if has_previous else None)
