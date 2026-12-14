"""The learned walkable chance: the 63k-parameter net, trained on press outcomes, ranking cells nothing has tested.

It never decides. A chance orders untried cells and adds cost to a route through unknown ground; a tested fact always
wins. The seed weights and the labels they were trained on come from runs/eyes (run.seed_stores copies them into a run's
memory/); every 300 new labels of a run the net is trained again on both. It reads no RAM and names no game.
"""
import base64
import json
import time
import zlib
from pathlib import Path

import numpy as np

from player.senses import CELL

STEPS, LR, BATCH, SEED = 300, 1e-3, 128, 0  # training settings, the same scripts/eyes_test.py use
EVERY, CAP = 300, 10.0  # new labels before one retrain, and the wall-clock cap of a retrain
WALKABLE = ("moved", "cut")


def net(seed=SEED):
    """The architecture: a 48-px patch in, one logit out. The one copy; scripts/eyes_test.py imports it too."""
    import torch
    torch.manual_seed(seed)
    return torch.nn.Sequential(torch.nn.Conv2d(1, 8, 3, 2), torch.nn.ReLU(), torch.nn.Conv2d(8, 16, 3, 2), torch.nn.ReLU(),
                               torch.nn.Flatten(), torch.nn.Linear(16 * 11 * 11, 32), torch.nn.ReLU(), torch.nn.Linear(32, 1))


def patch(a, r, c):
    """The 3 x 3 cells around (r, c), edge-padded at the frame border: the 48 x 48 px the net sees."""
    p = np.pad(a, CELL, mode="edge")
    return p[r * CELL:r * CELL + 3 * CELL, c * CELL:c * CELL + 3 * CELL]


def _tile(frame, col, row):
    return patch(np.asarray(frame.convert("L")), row, col).astype(np.uint8)


def _x(tile):
    return tile.astype(np.float32)[None] / 255  # (1, 48, 48)


class Eyes:
    """One run's net: its weights, the seed labels plus this run's, and the self-score it writes to the run folder."""

    def __init__(self, folder):
        self.folder, self.mem = Path(folder), Path(folder) / "memory"
        self.weights, self.base = self.mem / "eyes.pt", self.mem / "eyes.npz"
        self.rows, self.log, self.trains = self.mem / "eyes.labels.jsonl", self.folder / "eyes.jsonl", self.mem / "eyes.train.jsonl"
        self.model, self.mu, self.sd = None, 0.0, 1.0
        self.seed_X, self.seed_y = self._seed()
        self.new_X, self.new_y = self._rows()
        self.trained = len(self.new_y)
        if self.weights.exists(): self._load()

    def __getstate__(self): return {**self.__dict__, "seed_X": None, "seed_y": None}  # a checkpoint (player.run.save_player) leaves out the seed labels: memory/eyes.npz holds them
    def __setstate__(self, d): self.__dict__.update(d); self.seed_X, self.seed_y = self._seed()

    # ---- what it knows ----
    def ready(self): return self.model is not None

    def pending(self): return len(self.new_y) - self.trained

    def chance(self, frame, col, row):
        """The chance in 0..1 that the patch around screen cell (col, row) is walkable; None when nothing is trained."""
        if self.model is None or frame is None: return None
        import torch
        with torch.no_grad(): return float(torch.sigmoid(self.model((torch.as_tensor(_x(_tile(frame, col, row)))[None] - self.mu) / self.sd)))

    # ---- what play teaches ----
    def label(self, frame, col, row, outcome):
        """One press outcome as a label: moved and cut are walkable, blocked is not, anything else teaches nothing."""
        if frame is None or outcome not in ("moved", "blocked", "cut"): return None
        tile = _tile(frame, col, row)
        self.rows.parent.mkdir(parents=True, exist_ok=True)
        with self.rows.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"walkable": outcome in WALKABLE, "tile": base64.b64encode(zlib.compress(tile.tobytes(), 9)).decode()}) + "\n")
        self.new_X.append(tile); self.new_y.append(outcome in WALKABLE)
        return outcome in WALKABLE

    def score(self, step, direction, look, chance, outcome):
        """One row of the honest self-score: the chance before a press onto a look this run had not tested, and what it did."""
        self.folder.mkdir(parents=True, exist_ok=True)
        with self.log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"step": step, "dir": direction, "look": look, "chance": round(chance, 3), "outcome": outcome}) + "\n")

    def relearn(self, step=None):
        """Train again on the seed labels plus this run's once EVERY new ones are in: the seconds it took, or None."""
        if self.pending() < EVERY: return None
        took = self.learn()
        self.trained = len(self.new_y)
        self.trains.parent.mkdir(parents=True, exist_ok=True)
        with self.trains.open("a", encoding="utf-8") as stream: stream.write(json.dumps({"step": step, "seconds": took, "labels": len(self.new_y) + len(self.seed_y)}) + "\n")
        return took

    def learn(self, seconds=CAP):
        """Fit the net on the seed labels plus this run's, class-weighted, at most `seconds` of epochs; returns the seconds used."""
        import torch
        X = np.concatenate([self.seed_X, np.stack(self.new_X)]) if self.new_X else self.seed_X
        y = np.concatenate([self.seed_y, np.array(self.new_y, bool)])
        if not len(X): return 0.0
        model = net()
        xs, ys = torch.as_tensor(X.astype(np.float32) / 255)[:, None], torch.as_tensor(y.astype(np.float32)).unsqueeze(1)
        self.mu, self.sd = xs.mean(), xs.std() + 1e-6
        xs = (xs - self.mu) / self.sd
        pos, neg = max(1, int(y.sum())), max(1, len(y) - int(y.sum()))
        opt = torch.optim.Adam(model.parameters(), lr=LR)
        started, epochs = time.perf_counter(), STEPS
        for epoch in range(epochs):
            for i in range(0, len(xs), BATCH):
                opt.zero_grad(); torch.nn.functional.binary_cross_entropy_with_logits(model(xs[i:i + BATCH]), ys[i:i + BATCH], pos_weight=torch.tensor(neg / pos)).backward(); opt.step()
            if epoch == 0: epochs = min(STEPS, max(1, int(seconds / max(time.perf_counter() - started, 1e-6))))  # too slow: fewer epochs
        model.eval(); self.model = model
        self._save()
        return round(time.perf_counter() - started, 1)

    # ---- disk ----
    def _save(self):
        import torch
        self.weights.parent.mkdir(parents=True, exist_ok=True)
        torch.save({"net": self.model.state_dict(), "mu": float(self.mu), "sd": float(self.sd)}, self.weights)

    def _load(self):
        import torch
        doc = torch.load(self.weights, map_location="cpu", weights_only=False)
        self.model = net(); self.model.load_state_dict(doc["net"]); self.model.eval()
        self.mu, self.sd = doc["mu"], doc["sd"]

    def _seed(self):
        if not self.base.exists(): return np.zeros((0, CELL * 3, CELL * 3), np.uint8), np.zeros(0, bool)
        doc = np.load(self.base)
        return doc["X"].astype(np.uint8), doc["y"].astype(bool)

    def _rows(self):
        if not self.rows.exists(): return [], []
        X, y = [], []
        for line in self.rows.read_text(encoding="utf-8").splitlines():
            try: row = json.loads(line)
            except json.JSONDecodeError: continue
            X.append(np.frombuffer(zlib.decompress(base64.b64decode(row["tile"])), np.uint8).reshape(CELL * 3, CELL * 3)); y.append(bool(row["walkable"]))
        return X, y
