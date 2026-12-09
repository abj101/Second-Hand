"""Own-outcome eyes test: train the L1 net on what the harness's presses taught it, and score it on the frozen eyes set.
  python scripts/eyes2_test.py [arm ...]  ->  .tmp/eyes2/results.json + a table
Labels come from scripts/eyes2_labels.py (.tmp/eyes2: labels.jsonl, frames/); the test cells and their truth from the frozen
eyes set (.tmp/eyes/, scripts/eyes_set.py). T0 is L1's row in an earlier report, quoted and never rerun.
"""
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import scripts.eyes_test as eyes  # noqa: E402  (evaluate and face read its ROWS, set in main)
from player.senses import CELL, COLS, PLAYER, ROWS as NROWS, cells as cell_looks  # noqa: E402
from scripts.eyes2_labels import front  # noqa: E402
from scripts.eyes_test import HELD, PCELL, evaluate, face, key, load, measure, patch, tiny  # noqa: E402

OUT = Path(".tmp/eyes2")
FITS = ("m1_r39_boot", "m1_r14_boot", "m1_r16_boot", "m1_r13_boot", "m1_r15_boot",
        "m1_r28b_route", "m1_r34_route", "m1_r29_memory")
PER_LOOK, PER_LOOK_PRE, PRE_PATCHES, PRE_SECONDS = 40, 10, 2000, 120  # caps, so one arm stays minutes not hours
T0 = {"arm": "T0 L1 truth", "n": 3600, "acc": 0.989, "f1": 0.991, "unseen_n": 317, "unseen_acc": 0.915,
      "unseen_f1": 0.710, "false_walls": 10, "false_floors": 28, "seconds": "-"}  # an earlier report, quoted


# ---- labels and patches ----
def own_rows():
    return [json.loads(l) for l in (OUT / "labels.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def before_frames():
    """Every saved fit before frame (the frame a label was made in), by file name."""
    return {p.name: Image.open(p).convert("L") for p in sorted((OUT / "frames").glob("*.png"))}


def cell_of(row):
    """(row, col) of a label's cell, from its direction: the player always sits on (4, 4)."""
    col, row = front(row["dir"])
    return row, col


def by_look(rows):
    """Majority walkable of the labels of each look (a look labelled both ways keeps the stronger half)."""
    votes = defaultdict(list)
    for r in rows: votes[r["look"]].append(r["walkable"])
    return {look: sum(v) * 2 >= len(v) for look, v in votes.items()}


def in_patch(r, c):
    """Does the player's cell (4, 4) fall inside the 3 x 3 patch of cell (r, c)?"""
    return 0 <= PLAYER[1] - r + 1 <= 2 and 0 <= PLAYER[0] - c + 1 <= 2


def view(a, r, c, mask):
    """One 48-px patch, scaled 0..1; `mask` fills the player's own cell with the patch mean (O2)."""
    p = patch(a, r, c).astype(np.float32)
    if mask and in_patch(r, c):
        y, x = (PLAYER[1] - r + 1) * CELL, (PLAYER[0] - c + 1) * CELL
        p[y:y + CELL, x:x + CELL] = p.mean()
    return (p / 255)[None]


def labelled(rows, frames, mask):
    """O1/O2: each label's own cell, from the before frame it was made in."""
    X = np.stack([view(np.asarray(frames[Path(r["frame"]).name]), *cell_of(r), mask) for r in rows])
    return X, np.array([r["walkable"] for r in rows], np.float32)


def spread_set(frames, labels, mask=True, per_look=PER_LOOK):
    """O3: every cell of every before frame whose look has a label, thinned evenly to `per_look` cells per look."""
    picked = defaultdict(list)
    for name, img in frames.items():
        for r, row in enumerate(cell_looks(img)):
            for c, look in enumerate(row):
                if (r, c) != PCELL and look in labels: picked[look].append((name, r, c, labels[look]))
    X, y = [], []
    for items in picked.values():
        stride = max(1, len(items) // per_look)
        for name, r, c, got in items[::stride][:per_look]:
            X.append(view(np.asarray(frames[name]), r, c, mask)); y.append(got)
    return np.stack(X), np.array(y, np.float32)


def unlabelled(frames, labels, cap=PRE_PATCHES):
    """O4: patches of cells whose look has no label, thinned evenly over the frames."""
    out = []
    for name, img in frames.items():
        for r, row in enumerate(cell_looks(img)):
            for c, look in enumerate(row):
                if look not in labels and (r, c) != PCELL: out.append((name, r, c))
    stride = max(1, len(out) // cap)
    return np.stack([view(np.asarray(frames[n]), r, c, False) for n, r, c in out[::stride][:cap]])


# ---- training ----
def weighted(X, y, Xe, steps=300, lr=1e-3, seed=0, conv=None):
    """tiny's net and settings with a class-weighted loss (tiny takes no sample weights), optionally warm-started."""
    import torch
    torch.manual_seed(seed)
    net = torch.nn.Sequential(torch.nn.Conv2d(1, 8, 3, 2), torch.nn.ReLU(), torch.nn.Conv2d(8, 16, 3, 2), torch.nn.ReLU(),
                              torch.nn.Flatten(), torch.nn.Linear(16 * 11 * 11, 32), torch.nn.ReLU(), torch.nn.Linear(32, 1))
    if conv is not None: net[0].load_state_dict(conv[0]); net[2].load_state_dict(conv[1])
    X, y, Xe = torch.as_tensor(X), torch.as_tensor(y), torch.as_tensor(Xe)
    mu, sd = X.mean(), X.std() + 1e-6
    pos = max(1, int(y.sum())); neg = len(y) - pos
    opt = torch.optim.Adam(net.parameters(), lr=lr)
    Xs, ys = (X - mu) / sd, y.unsqueeze(1)
    for _ in range(steps):
        for i in range(0, len(Xs), 128):
            opt.zero_grad()
            torch.nn.functional.binary_cross_entropy_with_logits(net(Xs[i:i + 128]), ys[i:i + 128], pos_weight=torch.tensor(neg / pos)).backward()
            opt.step()
    with torch.no_grad(): return (net((Xe - mu) / sd) > 0).squeeze(1).numpy()


def pretrain(X, seconds=PRE_SECONDS, seed=0):
    """The two conv layers as a small autoencoder on unlabelled patches; returns their warm-start weights."""
    import torch
    torch.manual_seed(seed)
    enc = torch.nn.Sequential(torch.nn.Conv2d(1, 8, 3, 2), torch.nn.ReLU(), torch.nn.Conv2d(8, 16, 3, 2), torch.nn.ReLU())
    net = torch.nn.Sequential(enc, torch.nn.Flatten(), torch.nn.Linear(16 * 11 * 11, 48 * 48))
    X = torch.as_tensor(X)
    opt = torch.optim.Adam(net.parameters(), lr=1e-3)
    started = time.perf_counter()
    while time.perf_counter() - started < seconds:
        for i in range(0, len(X), 128):
            opt.zero_grad(); ((net(X[i:i + 128]) - X[i:i + 128].reshape(-1, 48 * 48)) ** 2).mean().backward(); opt.step()
    return [enc[0].state_dict(), enc[2].state_dict()]


# ---- scoring ----
def scores(name, preds, test, unseen, seconds):
    """evaluate() for the all-cells block (and the results file), measure() for this test's own unseen split."""
    out = evaluate(name, {"1": (1, preds)}, seconds)
    tr = [r["walkable"] for r in test]; pr = [preds.get(key(r)) for r in test]
    keep = [i for i, r in enumerate(test) if r["look"] in unseen]
    m = measure([tr[i] for i in keep], [pr[i] for i in keep], 1)
    row = {"arm": name, "n": out["metrics"]["1"]["all"]["n"], "acc": out["metrics"]["1"]["all"]["acc"],
           "f1": out["metrics"]["1"]["all"]["f1"], "false_walls": m["false_walls"], "false_floors": m["false_floors"],
           "unseen_n": m["n"], "unseen_acc": m["acc"], "unseen_f1": m["f1"], "seconds": round(seconds, 1)}
    print(json.dumps(row), flush=True)
    return row, out


def slice_of(own, test):
    """Test cells on maps where no label was made (the truth map id picks the slice; it never trains)."""
    maps = {}
    for run in set(HELD) | set(FITS):
        for line in (Path("runs") / run / "truth.jsonl").open(encoding="utf-8"):
            r = json.loads(line); maps[(run, r["step"])] = r["map"]
    labelled_maps = {r["map"] for r in own}
    cells = [r for r in test if maps.get((r["run"], r["state"])) not in labelled_maps]
    return cells


def agreement(own, rows):
    """Own-outcome label vs truth, per look the frozen set also has; saves up to 10 disagreeing cells as one image."""
    truth = defaultdict(list)
    for r in rows: truth[r["look"]].append(r["walkable"])
    mine = by_look(own)
    both = [look for look in mine if look in truth]
    bad = {look: (mine[look], sum(truth[look]) * 2 >= len(truth[look]), len(truth[look]))
           for look in both if mine[look] != (sum(truth[look]) * 2 >= len(truth[look]))}
    agreed = len(both) - len(bad)
    print(json.dumps({"looks_compared": len(both), "agree": agreed, "disagree": len(bad),
                      "share_labelled_looks": round(len(both) / max(1, len(mine)), 3),
                      "share_of_truth_looks": round(len(both) / max(1, len(truth)), 3),
                      "disagreements": {k: v for k, v in list(bad.items())[:10]}}), flush=True)
    if bad:
        crops, seen = [], set()
        for r in own:
            if r["look"] in bad and r["look"] not in seen:
                seen.add(r["look"])
                row, col = cell_of(r)
                crops.append(Image.open(OUT / r["frame"]).crop((col * CELL, row * CELL, (col + 1) * CELL, (row + 1) * CELL)))
        tiles = [(c.resize((64, 64), Image.NEAREST), bad[l]) for c, l in zip(crops, seen)]
        img = Image.new("RGB", (68 * len(tiles), 84), (255, 255, 255)); pen = ImageDraw.Draw(img)
        for i, (tile, (mine_l, truth_l, nn)) in enumerate(tiles):
            img.paste(tile.convert("RGB"), (2 + 68 * i, 2))
            pen.text((3 + 68 * i, 68), f"o{int(mine_l)} t{int(truth_l)} n{nn}", fill=(0, 0, 0))
        img.save(OUT / "disagreements.png")
    return len(both), agreed, len(bad)


# ---- arms ----
ARMS = ("O1", "O2", "O3", "O4")
WEIGHTED = False  # set in main from the label balance


def build(name, rows, frames, labels):
    """One arm's training set: O1 the label's own patch, O2 the same with the player masked, O3/O4 every cell whose look has a label."""
    if name == "O1": return labelled(rows, frames, False)
    if name == "O2": return labelled(rows, frames, True)
    return spread_set(frames, labels, True)


def fit(X, y, Xe, conv=None):
    return weighted(X, y, Xe, conv=conv) if conv is not None or WEIGHTED else tiny(X, y, Xe)


def test_patches(frames, test, mask):
    return np.stack([view(np.asarray(frames[(r["run"], r["state"])]), r["row"], r["col"], mask) for r in test])


def table(rows):
    print(f"{'arm':20} {'n':>5} {'acc':>6} {'f1':>6} {'u n':>5} {'u acc':>6} {'u f1':>6} {'FW':>5} {'FF':>5} {'s':>6}")
    for r in rows:
        print(f"{r['arm']:20} {r['n']:5} {str(r['acc']):>6} {str(r['f1']):>6} {r['unseen_n']:5} {str(r['unseen_acc']):>6} "
              f"{str(r['unseen_f1']):>6} {r['false_walls']:5} {r['false_floors']:5} {r['seconds']:6}")


def main(argv):
    global WEIGHTED
    rows, eye_frames = load()  # the frozen eyes set: truth and test cells
    eyes.ROWS[:] = rows
    own, frames = own_rows(), before_frames()
    test = face(rows, 1)
    labels = by_look(own)
    unseen = {r["look"] for r in test if r["look"] not in labels}
    blocked = sum(not r["walkable"] for r in own) / len(own)
    WEIGHTED = blocked < 0.2  # tiny's loop carries no class weights: weight the loss when blocked is a minority
    info = {"test_cells": len(test), "own_labels": len(own), "own_looks": len(labels), "blocked_share": round(blocked, 3),
            "unseen_looks": len(unseen), "unseen_cells": sum(r["look"] in unseen for r in test), "class_weighted": WEIGHTED}
    print(json.dumps(info), flush=True)
    info["agreement"] = agreement(own, rows)

    results, preds_of = [], {}
    for name in argv or ARMS:
        started = time.perf_counter()
        X, y = build(name, own, frames, labels)
        conv = pretrain(unlabelled(frames, labels)) if name == "O4" else None
        preds = fit(X, y, test_patches(eye_frames, test, name != "O1"), conv)
        got, _ = scores(name, dict(zip([key(r) for r in test], map(bool, preds))), test, unseen, time.perf_counter() - started)
        got.update(samples=int(len(y)), labels=len(own), looks=len(labels))
        results.append(got); preds_of[name] = preds

    best = max(results, key=lambda r: (r["unseen_n"] > 0, r["unseen_acc"] or 0, r["unseen_f1"] or 0))["arm"]
    print(f"best own-outcome arm: {best} ({best_row(results, best)['unseen_acc']} on {best_row(results, best)['unseen_n']} unseen cells)", flush=True)

    counts = []
    for k in (1, 3, len(FITS)):
        cut = [r for r in own if r["run"] in FITS[:k]]
        looks = by_look(cut)
        started = time.perf_counter()
        X, y = build(best, cut, frames, looks)
        preds = fit(X, y, test_patches(eye_frames, test, best != "O1"))
        got, _ = scores(f"{best} {k} run(s)", dict(zip([key(r) for r in test], map(bool, preds))), test, unseen, time.perf_counter() - started)
        got.update(samples=int(len(y)), labels=len(cut), looks=len(looks)); counts.append(got)

    # step 4: the last 20% of labels by time order, scored on those presses (no RAM) next to the unseen truth cells
    n = round(len(own) * 0.8)
    early, late = own[:n], own[n:]
    X, y = build(best, early, frames, by_look(early))
    conv = pretrain(unlabelled(frames, by_look(early))) if best == "O4" else None
    got = fit(X, y, labelled(late, frames, best != "O1")[0], conv)
    text = {"arm": f"{best} first 80%", "train_labels": len(early), "held_out_presses": len(late),
            "held_out_press_acc": round(float(np.mean(got == np.array([r["walkable"] for r in late], bool))), 3),
            "unseen_cell_acc": best_row(results, best)["unseen_acc"]}
    print(json.dumps(text), flush=True)

    cells = slice_of(own, test)
    pr = dict(zip([key(r) for r in test], preds_of[best]))
    m = measure([r["walkable"] for r in cells], [pr.get(key(r)) for r in cells], 1)
    text = {"arm": f"{best} no-label maps", **{k: m[k] for k in ("n", "acc", "f1", "false_walls", "false_floors")}}
    print(json.dumps(text), flush=True)

    table([T0] + results + counts)
    text_out = {"info": info, "rows": results + counts, "step4": text}
    (OUT / "results.json").write_text(json.dumps(text_out, indent=1), encoding="utf-8")


def best_row(rows, name):
    return next(r for r in rows if r["arm"] == name)


if __name__ == "__main__": main(sys.argv[1:])
