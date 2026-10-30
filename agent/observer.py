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
def bar_fill(image, box, pad=8, min_len=16):
    """Fill fraction of the outlined bar in box (0-1 fractions), or None.
    A bar: top and bottom lines of one colour over the same columns (>= min_len px), 2-6 rows apart, end caps of that colour on the
    rows between, and an interior row that is a fill run then an empty run (at most one colour change). Bars inside the given box
    win over bars only inside the padded box; then the longest. Fill = interior pixels before the colour change."""
    w, h = image.size
    bx = [round(box[0] * w), round(box[1] * h), round(box[2] * w), round(box[3] * h)]
    x0, y0, x1, y1 = max(0, bx[0] - pad), max(0, bx[1] - pad), min(w, bx[2] + pad), min(h, bx[3] + pad)
    a = np.asarray(image.convert("RGB"))[y0:y1, x0:x1].astype(np.int64); key = (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2]
    runs = {}
    for y, row in enumerate(key):
        x = 0
        while x < len(row):
            e = x
            while e + 1 < len(row) and row[e + 1] == row[x]: e += 1
            if e - x + 1 >= min_len: runs[(y, x, e)] = row[x]
            x = e + 1
    best = None
    for (y, l, r), c in runs.items():
        if l == 0 or r == key.shape[1] - 1: continue
        for k in range(2, 7):
            if runs.get((y + k, l, r)) != c or not all(key[i, l - 1] == c and key[i, r + 1] == c for i in range(y + 1, y + k)): continue
            inner = key[y + 1, l:r + 1]
            if np.count_nonzero(inner[1:] != inner[:-1]) > 1: break
            inside = bx[0] <= l + x0 and r + x0 < bx[2] and bx[1] <= y + y0 and y + k + y0 < bx[3]
            score = (inside, r - l)
            if best is None or score > best[0]: best = (score, y, l, r)
            break
    if best is None: return None
    _, y, l, r = best; inner = key[y + 1, l:r + 1]
    changes = np.flatnonzero(inner[1:] != inner[:-1])
    if len(changes): return float(changes[0] + 1) / len(inner)
    return 0.0 if inner[0] == key[y - 1, l] else 1.0  # uniform interior: empty when it matches the background just outside, else full

def changed(a: Image.Image, b: Image.Image, thresh: int = 16, mask=()) -> float:
    a, b = np.asarray(a).astype(np.int16, copy=False), np.asarray(b).astype(np.int16, copy=False)
    pixels = np.max(np.abs(a - b), axis=-1) > thresh
    if not mask: return float(np.mean(pixels))
    included = np.ones(pixels.shape, dtype=bool)
    h, w = pixels.shape
    for x0, y0, x1, y1 in mask:
        included[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = False
    return float(np.mean(pixels[included])) if included.any() else 0.0


def _residual(frames: list[Image.Image], shifts: list[tuple[int, int]]):
    if len(frames) < 2 or len(shifts) != len(frames): return None, 0, 0, False
    first = np.asarray(frames[0]).astype(np.int16); h, w = first.shape[:2]
    heat = np.zeros((h, w), dtype=np.uint16)
    for frame, (dx, dy) in zip(frames[1:], shifts[1:]):
        image = np.asarray(frame).astype(np.int16)
        sx, sy = w - abs(dx), h - abs(dy)
        if sx <= 0 or sy <= 0: continue
        a = first[max(-dy, 0):max(-dy, 0) + sy, max(-dx, 0):max(-dx, 0) + sx]
        b = image[max(dy, 0):max(dy, 0) + sy, max(dx, 0):max(dx, 0) + sx]
        changed_pixels = np.max(np.abs(a - b), axis=-1) > 16
        heat[max(-dy, 0):max(-dy, 0) + sy, max(-dx, 0):max(-dx, 0) + sx] += changed_pixels
    total = int(heat.sum())
    if not total: return None, 0, 0, False
    # infer one tile from this move's largest cumulative camera shift; callers already calibrate tile_px.
    tile = max(1, max(max(abs(x), abs(y)) for x, y in shifts))
    ys, xs = np.nonzero(heat)
    threshold = max(1, int(heat.max() * .2))
    ys, xs = np.nonzero(heat >= threshold)
    if not len(xs): return None, tile, 0, False
    raw = (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
    limit = max(1, int(1.5 * tile)); summed = np.pad(heat.cumsum(0, dtype=np.int64).cumsum(1, dtype=np.int64), ((1, 0), (1, 0)))
    best, best_weight = None, 0
    for y0 in range(h):
        y1 = min(h, y0 + limit)
        for x0 in range(w):
            x1 = min(w, x0 + limit)
            weight = int(summed[y1, x1] - summed[y0, x1] - summed[y1, x0] + summed[y0, x0])
            if weight > best_weight: best, best_weight = (x0, y0, x1, y1), weight
    coverage = best_weight / total
    if coverage < .8: return raw, tile, coverage, False
    x0, y0, x1, y1 = best
    ys, xs = np.nonzero(heat[y0:y1, x0:x1])
    return (x0 + int(xs.min()), y0 + int(ys.min()), x0 + int(xs.max()) + 1, y0 + int(ys.max()) + 1), tile, coverage, True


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
    quiet = max(1, quiet)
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

def for_model(img: Image.Image, long_side: int = 640) -> Image.Image:
    w, h = img.size
    if max(h, w) >= long_side:
        return img
    nw, nh = round(w * long_side / max(h, w)), round(h * long_side / max(h, w))
    return img.resize((nw, nh), Image.Resampling.NEAREST)

def snap(at: list[float], size: tuple[int, int], tile_px: int, phase: tuple[int, int] = (0, 0)) -> list[float]:
    w, h = size
    x, y = at[0] * w, at[1] * h
    x = phase[0] + round((x - phase[0] - tile_px / 2) / tile_px) * tile_px + tile_px / 2
    y = phase[1] + round((y - phase[1] - tile_px / 2) / tile_px) * tile_px + tile_px / 2
    return [min(1.0, max(0.0, x / w)), min(1.0, max(0.0, y / h))]

def cut(a: Image.Image, b: Image.Image, blank_seen: bool = False) -> bool:
    return blank_seen or (changed(a, b) > 0.5 and scroll(a, b) in (None, (0, 0)))  # a best shift of zero that leaves half the screen changed is no scroll
