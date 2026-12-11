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
                 input: str = "post", grab: Callable | None = None, send: Callable | None = None, focus: Callable | None = None) -> None:
        self.name, self.keys, self.crop, self.period = title, keys or dict(KEYS), crop, 1 / fps
        if grab is None or send is None or focus is None:
            hwnd = _find(title)
            post = input == "post"
            grab = grab or (lambda: _grab(hwnd))
            send = send or ((lambda vk, up: _post(hwnd, vk, up)) if post else _send)
            focus = focus or ((lambda: None) if post else (lambda: _focus(hwnd)))
        self._grab, self._send, self._focus = grab, send, focus
        self._seq, self._listeners, self._next = 0, [], time.monotonic()

    def inputs(self) -> tuple[str, ...]: return PAD
    def listen(self, fn): self._listeners.append(fn)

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
    def close(self) -> None: pass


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
                                 (gdi32, "GetDIBits", [H, H, U, U, H, H, U], I)):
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


def _grab(hwnd: int) -> Image.Image:
    """The window's client area as the window draws it, covered or not (~17 ms; a desktop copy would show whatever is on top)."""
    user32, gdi32, _ = _dlls()
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)): raise LookupError("the game window is gone")
    w, h = rect.right, rect.bottom
    screen = user32.GetDC(None); mem = gdi32.CreateCompatibleDC(screen); bmp = gdi32.CreateCompatibleBitmap(screen, w, h)
    try:
        gdi32.SelectObject(mem, bmp)
        if not user32.PrintWindow(hwnd, mem, 3): raise OSError("PrintWindow failed")  # PW_CLIENTONLY | PW_RENDERFULLCONTENT (GPU-drawn windows too)
        info = (ctypes.c_uint32 * 10)(40, w, -h & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)  # BITMAPINFOHEADER, top-down 32 bpp
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(mem, bmp, 0, h, buf, info, 0)
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1)
    finally:
        gdi32.DeleteObject(bmp); gdi32.DeleteDC(mem); user32.ReleaseDC(None, screen)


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


if __name__ == "__main__":
    env = WindowEnv(sys.argv[1], crop=parse_crop(sys.argv[2]) if len(sys.argv) > 2 else None)
    env._grab().save("window.png"); env.screenshot().save("window_160.png")
    print("saved window.png (client area) and window_160.png (what the agent sees)")
