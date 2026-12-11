from collections import deque
from dataclasses import dataclass
import hashlib
import time

import numpy as np
from PIL import Image


@dataclass
class Settle:
    frame: Image.Image
    settled: bool
    waited: int
    blank_seen: bool
    frame_stamp: dict | None = None
    scroll: tuple[int, int] = (0, 0)
    last_dir: str | None = None
    after_scroll: tuple[int, int] = (0, 0)
    arrival_frame: Image.Image | None = None

def _blank(img: Image.Image) -> bool:
    a = np.asarray(img).astype(np.uint32)  # one int per pixel: a flat sort, not a row-wise one (~10 ms -> <1 ms per frame)
    v = (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2] if a.ndim == 3 else a
    return bool(np.unique(v.ravel(), return_counts=True)[1].max() >= 0.99 * a.shape[0] * a.shape[1])  # fades are uniform; the NEW GAME menu is 95% white and must still settle


def frame_shift(prev, frame, max_shift=4, tile_px=None):
    a, b = np.asarray(prev), np.asarray(frame)
    if np.array_equal(a, b): return None
    top, bottom = _moving_rows(a, b)
    if bottom - top < a.shape[0] / 2: return None
    a, b = a[top:bottom], b[top:bottom]
    search_range = max_shift if tile_px is None else max(max_shift, 4, tile_px)
    if _zero_profile_is_best(a, b, search_range) and changed(prev, frame) <= .5: return None
    shift = scroll(a, b) if max_shift == 4 else scroll(a, b, max_shift)
    if shift is None and tile_px is not None: shift = scroll(a, b, max(4, tile_px))
    return shift if shift is not None else "cut" if changed(prev, frame) > .5 else None

# horizontal left-to-right bars only; add vertical, segmented, or gradient shapes when needed.

def changed(a: Image.Image, b: Image.Image, thresh: int = 16, mask=()) -> float:
    a, b = np.asarray(a).astype(np.int16, copy=False), np.asarray(b).astype(np.int16, copy=False)
    pixels = np.max(np.abs(a - b), axis=-1) > thresh
    if not mask: return float(np.mean(pixels))
    included = np.ones(pixels.shape, dtype=bool)
    h, w = pixels.shape
    for x0, y0, x1, y1 in mask:
        included[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = False
    return float(np.mean(pixels[included])) if included.any() else 0.0


def wait_settled(env, *, quiet: int = 24, max_frames: int = 600, memory: int = 256) -> Settle:
    total, tail, last_dir, crossed, arrival, previous = [0, 0], [0, 0], None, False, None, None
    def motion(prev, frame, is_blank):
        nonlocal last_dir, crossed, arrival, previous
        # one cut per settle; later blanks remain in the destination segment.
        if is_blank: crossed, previous = True, None; return
        if crossed:
            if arrival is None: arrival = frame
            prev, previous = previous, frame
        if prev is None: return
        shift = frame_shift(prev, frame, 4)
        if isinstance(shift, tuple) and any(shift):
            acc = tail if crossed else total; acc[:] = [acc[i] + shift[i] for i in (0, 1)]
            if not crossed: last_dir = ("RIGHT" if shift[0] < 0 else "LEFT") if shift[0] else ("DOWN" if shift[1] < 0 else "UP")
    result = lambda frame, settled, waited, blank, stamp=None: Settle(frame, settled, waited, blank, stamp, tuple(total), last_dir, tuple(tail), arrival)
    quiet, max_frames = max(1, quiet), min(max_frames, getattr(env, "settle_frames", max_frames))  # a real-time env caps the wait in its own frames
    snapshot = getattr(env, "snapshot", None)
    wait_frame = getattr(env, "wait_frame", None)
    if callable(snapshot) and callable(wait_frame):
        current = snapshot()
        frame = current.image
        last = frame if not _blank(frame) else None
        last_snapshot = current if last is not None else None
        blank_seen = last is None
        hashes = deque([hashlib.sha256(frame.tobytes()).digest()], maxlen=max(quiet, memory))
        consecutive = waited = 0
        deadline = time.monotonic() + max(0.05, max_frames / 60)
        for _ in range(max_frames):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                current = wait_frame(current, timeout=remaining)
            except TimeoutError:
                break
            except Exception as error:
                if type(error).__name__ != "FrameGenerationChanged": raise
                current = snapshot(); frame = current.image; is_blank = _blank(frame)
                last, last_snapshot = (None, None) if is_blank else (frame, current)
                blank_seen = is_blank
                hashes = deque([hashlib.sha256(frame.tobytes()).digest()], maxlen=max(quiet, memory))
                consecutive = 0
                continue
            waited += 1
            frame = current.image
            is_blank = _blank(frame)
            blank_seen = blank_seen or is_blank
            motion(last, frame, is_blank)
            if not is_blank: last, last_snapshot = frame, current
            key = hashlib.sha256(frame.tobytes()).digest()
            is_quiet = key in hashes and not is_blank
            consecutive = consecutive + 1 if is_quiet else 0
            hashes.append(key)
            if consecutive >= quiet:
                return result(frame, True, waited, blank_seen, _frame_stamp(current))
        return result(last if last is not None else frame, False, waited, blank_seen, _frame_stamp(last_snapshot or current))
    frame = env.screenshot()
    last = frame if not _blank(frame) else None
    blank_seen = last is None
    hashes = deque([hashlib.sha256(frame.tobytes()).digest()], maxlen=max(quiet, memory))
    consecutive = waited = 0
    for waited in range(1, max_frames + 1):
        env.tick()
        frame = env.screenshot()
        is_blank = _blank(frame)
        blank_seen = blank_seen or is_blank
        motion(last, frame, is_blank)
        if not is_blank: last = frame
        key = hashlib.sha256(frame.tobytes()).digest()
        is_quiet = key in hashes and not is_blank
        consecutive = consecutive + 1 if is_quiet else 0
        hashes.append(key)
        if consecutive >= quiet:
            return result(frame, True, waited, blank_seen)
    return result(last if last is not None else frame, False, waited, blank_seen)


def _frame_stamp(snapshot) -> dict:
    return {key: getattr(snapshot, key) for key in ("generation", "frame_seq", "captured_monotonic")}

def _moving_rows(a, b):
    same = np.all(np.asarray(a) == np.asarray(b), axis=tuple(range(1, np.asarray(a).ndim)))
    rows = np.flatnonzero(~same)
    return (int(rows[0]), int(rows[-1]) + 1) if len(rows) else (0, 0)


def _zero_profile_is_best(a, b, max_shift):
    if max_shift < 1: return False
    a, b = np.asarray(a), np.asarray(b)
    row_axes = tuple(range(1, a.ndim)); col_axes = (0,) + tuple(range(2, a.ndim))
    for axis in (row_axes, col_axes):
        pa, pb = a.mean(axis=axis), b.mean(axis=axis); scores = []
        for shift in range(-max_shift, max_shift + 1):
            size = len(pa) - abs(shift)
            aa = pa[max(-shift, 0):max(-shift, 0) + size]
            bb = pb[max(shift, 0):max(shift, 0) + size]
            scores.append(float(np.mean(np.abs(aa - bb))))
        zero = scores[max_shift]
        if not all(zero < score for i, score in enumerate(scores) if i != max_shift): return False
    return True


def scroll(a: Image.Image, b: Image.Image, max_shift: int = 4) -> tuple[int, int] | None:
    a, b = np.asarray(a).astype(np.int16, copy=False), np.asarray(b).astype(np.int16, copy=False)
    h, w = a.shape[:2]
    scores = []
    for dy in range(-max_shift, max_shift + 1):
        for dx in range(-max_shift, max_shift + 1):
            sx, sy = w - abs(dx), h - abs(dy)
            aa = a[max(-dy, 0):max(-dy, 0) + sy, max(-dx, 0):max(-dx, 0) + sx]
            bb = b[max(dy, 0):max(dy, 0) + sy, max(dx, 0):max(dx, 0) + sx]
            scores.append((float(np.mean(np.abs(aa - bb))), dx, dy))
    scores.sort()
    # 1.0 MAE unit is the ambiguity margin; raise if noisy captures need stricter matching.
    if len(scores) < 2 or scores[1][0] - scores[0][0] < 1.0:
        return None
    return scores[0][1], scores[0][2]


def cut(a: Image.Image, b: Image.Image, blank_seen: bool = False) -> bool:
    return blank_seen or (changed(a, b) > 0.5 and scroll(a, b) in (None, (0, 0)))  # a best shift of zero that leaves half the screen changed is no scroll
