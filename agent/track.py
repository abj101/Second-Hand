"""Odometer: how far the camera scrolled between frames, from the emulated frames alone (0 requests)."""
from bisect import bisect_left
from threading import RLock

import numpy as np
from agent.observer import _blank, frame_shift

class Odometer:
    def __init__(self, tile_px=None):
        self.tile_px, self.lock, self.seq, self.held = tile_px, RLock(), None, None
        self._previous = None
        self._segments, self._open, self._blank_wait = [], self._new(), False
    def __getstate__(self): return {**self.__dict__, "lock": None}  # a checkpoint saves the player state (player.run.save_player); a lock does not pickle
    def __setstate__(self, d): self.__dict__.update(d, lock=RLock())
    @staticmethod
    def _new(): return {"moves": [], "cut": None, "gap": False, "arrival": None, "frames": 0, "uncertain": 0, "_seqs": [], "_uncertain": [], "_end": None}
    def _close(self, cut=None, gap=False, seq=None):
        self._open["cut"], self._open["gap"], self._open["_end"] = cut, gap, seq
        self._segments.append(self._open); self._open = self._new()
        self._previous = None
    def __call__(self, frame, seq): self._process(frame, seq)
    def _segment_for(self, seq):
        for segment in self._segments + [self._open]:
            seqs = segment["_seqs"]; index = bisect_left(seqs, seq)
            if index < len(seqs) and seqs[index] == seq: return segment, index
        return None, None
    def verdict(self, seq):
        if seq is None: return None
        with self.lock:
            segment, index = self._segment_for(seq)
            if segment is None or segment["cut"] == "blank" and seq == segment["_end"]: return None
            if index == 0 and segment["arrival"] is not None: return None
            moves = segment["moves"]; i = bisect_left(moves, seq, key=lambda move: move[0])
            move = moves[i] if i < len(moves) and moves[i][0] == seq else None
            return (move[1], move[2]) if move else (0, 0)
    def _process(self, frame, seq):
        with self.lock: previous, blank_wait = self._previous, self._blank_wait
        if frame is not None:
            arr = np.asarray(frame).astype(np.int16)
            if previous is not None and np.array_equal(previous, arr):
                with self.lock: self.seq = seq; self._open["frames"] += 1; self._open["_seqs"].append(seq)
                return
            blank = _blank(frame)
            shift = None if blank or previous is None else frame_shift(previous, arr, 4, self.tile_px)
        with self.lock:
            self.seq = seq
            if frame is None: self._close(gap=True, seq=seq); return
            if blank_wait and blank: return
            self._open["frames"] += 1; self._open["_seqs"].append(seq)
            if blank:
                self._close("blank", seq=seq); self._blank_wait = True; return
            if self._blank_wait: self._blank_wait = False
            if previous is None or self._previous is None: self._open["arrival"] = frame.copy()
            elif shift == "cut":
                self._open["frames"] -= 1; self._open["_seqs"].pop()
                self._close("jump", seq=seq - 1)
                self._open["frames"], self._open["_seqs"], self._open["arrival"] = 1, [seq], frame.copy()
            elif shift is None: self._open["uncertain"] += 1; self._open["_uncertain"].append(seq)
            elif any(shift): self._open["moves"].append((seq, *shift, self.held))
            self._previous = arr
    def take(self, through=None):
        with self.lock:
            limit = self.seq if through is None else through
            out, keep = [], []
            for segment in self._segments + [self._open]:
                seqs = segment["_seqs"]; n = sum(seq <= limit for seq in seqs)
                closed = segment["_end"] is not None and segment["_end"] <= limit
                if not n and not closed: keep.append(segment); continue
                part = {key: segment[key] for key in ("moves", "cut", "gap", "arrival", "frames", "uncertain")}
                part["start"], part["end"] = (seqs[0], seqs[n - 1]) if n else (None, None)
                part["moves"] = [move for move in segment["moves"] if move[0] <= limit]
                part["frames"], part["uncertain"] = n, sum(seq <= limit for seq in segment["_uncertain"])
                if n < len(seqs) or not closed: part["cut"], part["gap"] = None, False
                out.append(part)
                if not closed:
                    rest = self._new(); rest.update({"moves": [move for move in segment["moves"] if move[0] > limit], "_seqs": [seq for seq in seqs if seq > limit], "_uncertain": [seq for seq in segment["_uncertain"] if seq > limit], "frames": len(seqs) - n, "uncertain": sum(seq > limit for seq in segment["_uncertain"]), "cut": segment["cut"], "gap": segment["gap"], "arrival": None if n else segment["arrival"], "_end": segment["_end"]})
                    keep.append(rest)
            self._open = keep[-1] if keep and keep[-1]["_end"] is None else self._new()
            self._segments = keep[:-1] if self._open is not None and keep and keep[-1] is self._open else keep
            return out
    def reset(self):
        with self.lock: self._previous = None; self._segments, self._open, self._blank_wait = [], self._new(), False
