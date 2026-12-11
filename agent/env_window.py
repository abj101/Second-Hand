"""A game in a desktop window (Windows): frames are the window's own client area (PrintWindow, so other windows on top
do not get in), scaled to the agent's 160x144. Keys are posted to the window as key messages, so it plays in the
background and never takes focus; a game that ignores those (DirectInput, raw input) needs input="focus": SendInput, as a
real keyboard, with the game window brought to the front before every press.

  python -m agent.env_window "mGBA"   # saves window.png (the client area) and window_160.png (what the agent sees)
"""
from __future__ import annotations

import ctypes
import functools
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable

from PIL import Image

SIZE = (160, 144)
PAD = ("UP", "DOWN", "LEFT", "RIGHT", "A", "B", "START", "SELECT")
KEYS = {"UP": "up", "DOWN": "down", "LEFT": "left", "RIGHT": "right", "A": "x", "B": "z", "START": "enter", "SELECT": "backspace"}  # mGBA's default keyboard map
VK = {"up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "enter": 0x0D, "backspace": 0x08, "space": 0x20, "tab": 0x09, "esc": 0x1B,
      "shift": 0x10, "ctrl": 0x11, "alt": 0x12} | {c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}
EXTENDED = {0x25, 0x26, 0x27, 0x28}  # arrow keys need the extended flag or they arrive as the number pad


def parse_keys(text: str) -> dict[str, str]:
    """'A=a,B=s' -> KEYS with those pad buttons remapped; every key name must be one VK knows."""
    keys = dict(KEYS)
    for part in filter(None, (p.strip() for p in text.split(","))):
        pad, _, key = part.partition("=")
        pad, key = pad.strip().upper(), key.strip().lower()
        if pad not in PAD or key not in VK:
            raise ValueError(f"bad key map entry {part!r}: use PAD=key with PAD in {', '.join(PAD)} and key in {', '.join(VK)}")
        keys[pad] = key
    return keys


def parse_crop(text: str) -> tuple[int, int, int, int]:
    """'x,y,w,h' in client-area pixels -> (left, top, right, bottom)."""
    x, y, w, h = (int(v) for v in text.split(","))
    if w <= 0 or h <= 0: raise ValueError("crop width and height must be positive")
    return x, y, x + w, y + h


class WindowEnv:
    """The env the player drives (screenshot, press, tick, listen), over a live window. Time runs on its own: tick(n) waits n/fps seconds.
    `grab() -> Image` (the client area), `send(vk, up)` and `focus()` are the Windows boundary; tests pass fakes."""

    name: str
    settle_frames = 120  # wait_settled's cap: 2 s at 60 fps; the default 600 frames is 10 real seconds on a screen that never goes still

    def __init__(self, title: str, *, keys: dict[str, str] | None = None, crop: tuple[int, int, int, int] | None = None, fps: float = 60.0,
                 input: str = "post", mute: bool = False, grab: Callable | None = None, send: Callable | None = None, focus: Callable | None = None,
                 muter: Callable[[bool], int] | None = None) -> None:
        self.name, self.keys, self.crop, self.period = title, keys or dict(KEYS), crop, 1 / fps
        if grab is None or send is None or focus is None or (mute and muter is None):
            hwnd = _find(title)
            muter = muter or (lambda on, pid=_pid(hwnd): _mute(pid, on))
            post = input == "post"
            grab = grab or grabber(lambda fast: _grab(hwnd, fast))
            send = send or ((lambda vk, up: _post(hwnd, vk, up)) if post else _send)
            focus = focus or ((lambda: None) if post else (lambda: _focus(hwnd)))
        self._grab, self._send, self._focus = grab, send, focus
        self._seq, self._listeners, self._next, self._stop = 0, [], time.monotonic(), threading.Event()
        self._muter, self._muted = (muter, False) if mute else (None, True)
        self._mute_now()

    def _mute_now(self) -> None:
        """The game's sound is muted once its process has an audio session; until then every press tries again."""
        if not self._muted: self._muted = self._muter(True) > 0

    def inputs(self) -> tuple[str, ...]: return PAD
    def listen(self, fn): self._listeners.append(fn)

    def watch(self, fn) -> None:
        """Call fn(image, seq) from a thread of its own at the game's frame rate until close(), whatever the agent is doing:
        the game runs on while the model thinks, and a viewer fed from here shows it as it happens."""
        def loop():
            seq, due = 0, time.monotonic()
            while not self._stop.is_set():
                try: fn(self.screenshot(), seq := seq + 1)
                except Exception as e: print(f"window watch stopped: {e}", file=sys.stderr, flush=True); return  # the window closed
                due = max(due + self.period, time.monotonic()); self._stop.wait(due - time.monotonic())
        threading.Thread(target=loop, name="window-watch", daemon=True).start()

    def screenshot(self) -> Image.Image:
        image = self._grab().convert("RGB")
        if self.crop: image = image.crop(self.crop)
        return image if image.size == SIZE else image.resize(SIZE, Image.NEAREST)  # nearest keeps an integer-scaled emulator's pixels exact

    def _tick(self, on_frame=None) -> None:
        self._next = max(self._next + self.period, time.monotonic())
        time.sleep(max(0.0, self._next - time.monotonic()))
        self._seq += 1
        if on_frame or self._listeners:
            image = self.screenshot()
            for listener in self._listeners: listener(image, self._seq)
            if on_frame: on_frame(image)

    def tick(self, frames: int = 1) -> None:
        for _ in range(frames): self._tick()

    def press(self, key: str, frames: int = 8, on_frame: Callable[[Image.Image], None] | None = None) -> None:
        if key not in PAD: raise ValueError(f"Unsupported pad input: {key}")
        self._mute_now()
        self._focus()
        vk = VK[self.keys[key]]
        self._send(vk, False)
        try:
            for _ in range(frames): self._tick(on_frame)
        finally:
            self._send(vk, True)
        for _ in range(8): self._tick(on_frame)

    def save(self, path: str) -> None: raise NotImplementedError("a window game has no save states here; use the game's own save")
    load = save
    def close(self) -> None:
        self._stop.set()
        if self._muter and self._muted: self._muter(False)  # give the game its sound back


# ---- the Windows boundary (ctypes, no extra packages) ----

@functools.cache
def _dlls():
    """user32, gdi32, kernel32 with every handle typed as a pointer (an untyped call truncates 64-bit handles); loaded once."""
    if sys.platform != "win32": raise OSError("--window needs Windows")
    user32, gdi32, kernel32 = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32"), ctypes.WinDLL("kernel32")
    H, I, U = ctypes.c_void_p, ctypes.c_int, wintypes.UINT
    for dll, name, args, res in ((user32, "GetDC", [H], H), (user32, "ReleaseDC", [H, H], I), (user32, "GetForegroundWindow", [], H),
                                 (user32, "GetWindowThreadProcessId", [H, H], wintypes.DWORD), (user32, "SetForegroundWindow", [H], wintypes.BOOL),
                                 (user32, "BringWindowToTop", [H], wintypes.BOOL), (user32, "IsIconic", [H], wintypes.BOOL), (user32, "ShowWindow", [H, I], wintypes.BOOL),
                                 (user32, "GetClientRect", [H, H], wintypes.BOOL), (user32, "PrintWindow", [H, H, U], wintypes.BOOL), (user32, "PostMessageW", [H, U, ctypes.c_size_t, ctypes.c_ssize_t], wintypes.BOOL),
                                 (user32, "GetWindowTextLengthW", [H], I), (user32, "GetWindowTextW", [H, wintypes.LPWSTR, I], I), (user32, "IsWindowVisible", [H], wintypes.BOOL),
                                 (gdi32, "CreateCompatibleDC", [H], H), (gdi32, "CreateCompatibleBitmap", [H, I, I], H), (gdi32, "SelectObject", [H, H], H),
                                 (gdi32, "DeleteObject", [H], wintypes.BOOL), (gdi32, "DeleteDC", [H], wintypes.BOOL),
                                 (gdi32, "GetDIBits", [H, H, U, U, H, H, U], I), (gdi32, "BitBlt", [H, I, I, I, I, H, I, I, wintypes.DWORD], wintypes.BOOL)):
        getattr(dll, name).argtypes, getattr(dll, name).restype = args, res
    try: user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2: client rects in real pixels
    except (AttributeError, OSError): pass
    return user32, gdi32, kernel32


def _user32(): return _dlls()[0]


def _find(title: str) -> int:
    """The first visible top-level window whose title contains `title` (case ignored)."""
    user32, found, want = _user32(), [], title.lower()
    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1); user32.GetWindowTextW(hwnd, buf, n + 1)
            if want in buf.value.lower(): found.append(hwnd); return False
        return True
    user32.EnumWindows(each, 0)
    if not found: raise LookupError(f"no visible window with {title!r} in its title")
    return found[0]


def _focus(hwnd: int) -> None:
    """Keys go to whatever has focus, so nothing is sent unless the game window does."""
    user32 = _user32()
    if user32.GetForegroundWindow() == hwnd: return
    if user32.IsIconic(hwnd): user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Windows lets only the foreground thread hand focus over, so borrow its input queue for the switch
    ours, theirs = _dlls()[2].GetCurrentThreadId(), user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    attached = theirs and theirs != ours and user32.AttachThreadInput(ours, theirs, True)
    try: user32.BringWindowToTop(hwnd); user32.SetForegroundWindow(hwnd)
    finally:
        if attached: user32.AttachThreadInput(ours, theirs, False)
    time.sleep(0.05)
    if user32.GetForegroundWindow() != hwnd:
        raise RuntimeError("the game window does not have focus; click it and run again")


def _grab(hwnd: int, fast: bool = False) -> Image.Image:
    """The window's client area as the window draws it, covered or not. PrintWindow asks the compositor for a full render
    (GPU-drawn windows too) and waits for its next frame, ~17 ms; fast copies the window's own surface (BitBlt, ~1 ms),
    which a GPU-drawn window can leave black. A desktop copy would show whatever is on top, so neither reads the screen."""
    user32, gdi32, _ = _dlls()
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)): raise LookupError("the game window is gone")
    w, h = rect.right, rect.bottom
    screen = user32.GetDC(None); mem = gdi32.CreateCompatibleDC(screen); bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    try:
        gdi32.SelectObject(mem, bmp)
        if fast:
            window = user32.GetDC(hwnd)
            try: ok = gdi32.BitBlt(mem, 0, 0, w, h, window, 0, 0, 0x00CC0020)  # SRCCOPY
            finally: user32.ReleaseDC(hwnd, window)
            if not ok: raise OSError("BitBlt failed")
        elif not user32.PrintWindow(hwnd, mem, 3): raise OSError("PrintWindow failed")  # PW_CLIENTONLY | PW_RENDERFULLCONTENT
        info = (ctypes.c_uint32 * 10)(40, w, -h & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)  # BITMAPINFOHEADER, top-down 32 bpp
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem, bmp, 0, h, buf, info, 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.DeleteObject(bmp); gdi32.DeleteDC(mem); user32.ReleaseDC(None, screen)


def grabber(grab: Callable[[bool], Image.Image], tries: int = 20) -> Callable[[], Image.Image]:
    """grab(fast) -> a grab that takes the fast path once it has shown the same picture as the full render on a frame that is not
    one flat colour (a blank frame proves nothing); after `tries` mismatches (a GPU-drawn window, or a game that kept moving
    between the two) it stays on the full render, which is always right, only slower."""
    state = {"fast": None, "left": tries}
    def grab_one():
        if state["fast"]: return grab(True)
        full = grab(False)
        if state["fast"] is None and any(lo != hi for lo, hi in full.getextrema()):
            if grab(True).tobytes() == full.tobytes(): state["fast"] = True
            else:
                state["left"] -= 1
                if not state["left"]: state["fast"] = False
        return full
    return grab_one


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("pad", ctypes.c_byte * 32)]  # the union is as big as MOUSEINPUT
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _post(hwnd: int, vk: int, up: bool) -> None:
    """WM_KEYDOWN / WM_KEYUP straight to the window, with the scan code in lParam the way the keyboard driver fills it."""
    user32 = _user32()
    lparam = 1 | user32.MapVirtualKeyW(vk, 0) << 16 | (vk in EXTENDED) << 24 | (0xC0000000 if up else 0)
    if not user32.PostMessageW(hwnd, 0x0101 if up else 0x0100, vk, lparam): raise LookupError("the game window is gone")


def _send(vk: int, up: bool) -> None:
    """One key down or up as a hardware scan code, so games reading DirectInput or raw input see it too."""
    user32 = _user32()
    flags = 0x0008 | (0x0002 if up else 0) | (0x0001 if vk in EXTENDED else 0)  # SCANCODE | KEYUP | EXTENDEDKEY
    event = _INPUT(1, _INPUT._U(ki=_KEYBDINPUT(0, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)))
    if user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_INPUT)) != 1: raise OSError(ctypes.get_last_error(), "SendInput was blocked")


def _pid(hwnd: int) -> int:
    pid = wintypes.DWORD(); _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid)); return pid.value


def _guid(text: str):
    g = (ctypes.c_byte * 16)(); ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(g)); return g


def _com(ptr, index: int, *args):
    """Call method `index` of a COM interface pointer (its vtable slot); a failed HRESULT raises OSError. Pass ctypes instances, not byref()."""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *[type(a) for a in args])(vtbl[index])(ptr, *args)


def _mute(pid: int, on: bool) -> int:
    """Mute (or unmute) every audio session of process `pid` on every active output device, as the volume mixer does; returns
    how many. A process gets a session only once it plays sound, so 0 can mean 'not yet'."""
    ole32, P = ctypes.oledll.ole32, ctypes.c_void_p
    try: ole32.CoInitializeEx(None, 2)  # apartment-threaded: the audio session objects answer QueryInterface only there
    except OSError: pass  # this thread is already initialised in another mode, which works as well
    held, done = [], 0
    def get(ptr, index, *args):
        res = P(); _com(ptr, index, *args, ctypes.pointer(res)); held.append(res); return res
    try:
        enum = P(); held.append(enum)
        ole32.CoCreateInstance(_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), None, 23, _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}"), ctypes.byref(enum))
        devices = get(enum, 3, ctypes.c_int(0), wintypes.DWORD(1))                         # EnumAudioEndpoints(eRender, ACTIVE)
        count = wintypes.UINT(); _com(devices, 3, ctypes.pointer(count))
        for d in range(count.value):
            device = get(devices, 4, wintypes.UINT(d))
            manager = get(device, 3, ctypes.pointer(_guid("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")), wintypes.DWORD(23), P())  # Activate(IAudioSessionManager2)
            sessions = get(manager, 5)                                                      # GetSessionEnumerator
            n = ctypes.c_int(); _com(sessions, 3, ctypes.pointer(n))
            for i in range(n.value):
                control = get(sessions, 4, ctypes.c_int(i))
                control2 = get(control, 0, ctypes.pointer(_guid("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")))  # QueryInterface(IAudioSessionControl2)
                owner = wintypes.DWORD(); _com(control2, 14, ctypes.pointer(owner))           # GetProcessId
                if owner.value != pid: continue
                volume = get(control, 0, ctypes.pointer(_guid("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")))  # QueryInterface(ISimpleAudioVolume)
                _com(volume, 5, wintypes.BOOL(on), P()); done += 1                          # SetMute(on, no event context)
    finally:
        for ptr in reversed(held):
            if ptr: _com(ptr, 2)                                                            # Release
    return done


if __name__ == "__main__":
    env = WindowEnv(sys.argv[1], crop=parse_crop(sys.argv[2]) if len(sys.argv) > 2 else None)
    env._grab().save("window.png"); env.screenshot().save("window_160.png")
    print("saved window.png (client area) and window_160.png (what the agent sees)")
