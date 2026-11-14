"""Score ways of seeing on the frozen eyes set (.tmp/eyes from scripts/eyes_set.py). Faces never trained on are the test.
  python scripts/eyes_test.py B0 B1 B2 L1 L2 L3 V0 V1 V2 V3 V4  ->  .tmp/eyes/results/<arm>.json + a table
Model answers and frozen embeddings are cached on disk by image bytes, so a rerun costs nothing; an arm whose result file
exists is skipped. Baselines and learned arms: Q1, Q2, Q3 (M1..L3), Q1 only for B0..B2. Vision arms: Q1 only (V3: Q2).
"""
import hashlib
import json
import pickle
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from player.eyes import patch  # noqa: E402
from player.map import WALK  # noqa: E402
from player.senses import CELL, PLAYER  # noqa: E402

OUT = Path(".tmp/eyes")  # written by scripts/eyes_set.py
HELD = ("m1_r35_heading", "m1_r38_boot")
CACHE, RESULTS = OUT / "cache", OUT / "results"
CAP = 150  # distinct held-out looks one vision arm may ask about
PCELL = (PLAYER[1], PLAYER[0])  # (row, col) of the player, never scored
TRUTH = {1: lambda r: r["walkable"], 2: lambda r: r["sprite"], 3: lambda r: r["door"]}


def load():
    rows = [json.loads(l) for l in (OUT / "set.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    frames = {}
    for path in (OUT / "frames").glob("*.png"):
        run, step = path.stem.rsplit("_", 1)
        frames[(run, int(step))] = np.asarray(Image.open(path).convert("L"))
    return rows, frames


def key(r): return (r["run"], r["state"], r["row"], r["col"])


def cell(a, r, c): return a[r * CELL:(r + 1) * CELL, c * CELL:(c + 1) * CELL]


def fit_rows(rows): return [r for r in rows if r["run"] not in HELD and (r["row"], r["col"]) != PCELL]


def face(rows, q):
    """Held-out scoring cells: never the player's own, and for walkability never a cell with a sprite in it."""
    return [r for r in rows if r["run"] in HELD and (r["row"], r["col"]) != PCELL and not (q == 1 and r["sprite"])]


def measure(truth, pred, q):
    known = [(t, p) for t, p in zip(truth, pred) if p is not None]
    tp = sum(bool(t) and bool(p) for t, p in known); fp = sum(not t and bool(p) for t, p in known)
    fn = sum(bool(t) and not p for t, p in known); tn = sum(not t and not p for t, p in known)
    prec = tp / (tp + fp) if tp + fp else None; rec = tp / (tp + fn) if tp + fn else None
    out = {"n": len(known), "pos": tp + fn, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
           "acc": round((tp + tn) / len(known), 3) if known else None,
           "f1": round(2 * prec * rec / (prec + rec), 3) if prec and rec else None,
           "coverage": round(len(known) / len(truth), 3) if truth else None}
    if q == 1: out["false_walls"], out["false_floors"] = fn, fp
    return out


def evaluate(arm, results, seconds, asked=None, gpu_mb=None):
    """`results`: label -> (question, {cell key: value}). Writes .tmp/eyes/results/<arm>.json."""
    frames = len({(r["run"], r["state"]) for r in ROWS if r["run"] in HELD})
    out = {"arm": arm, "asked": asked, "gpu_mb": gpu_mb, "seconds": round(seconds, 1),
           "ms_frame": round(seconds * 1000 / frames, 1), "ms_cell": round(seconds * 1000 / (len(face(ROWS, 1))), 3),
           "metrics": {}}
    for label, (q, preds) in results.items():
        rows = face(ROWS, q); tr = [TRUTH[q](r) for r in rows]; pr = [preds.get(key(r)) for r in rows]
        keep = [i for i, r in enumerate(rows) if not r["seen_in_fit"]]
        out["metrics"][label] = {"all": measure(tr, pr, q), "unseen": measure([tr[i] for i in keep], [pr[i] for i in keep], q)}
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"{arm}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


# ---- baselines (no model) ----
def b0(rows, frames):
    fit = fit_rows(rows)
    m = Counter(r["walkable"] for r in fit).most_common(1)[0][0]
    return {"1": (1, {key(r): m for r in face(rows, 1)})}


def b1(rows, frames):
    """The harness's `alike`: the answer of the most similar fit look, when at least 75% of pixels match."""
    by = {}
    for r in fit_rows(rows): by.setdefault(r["look"], []).append(r)
    E = np.stack([cell(frames[(v[0]["run"], v[0]["state"])], v[0]["row"], v[0]["col"]).astype(np.int16).ravel() for v in by.values()])
    lab = np.array([sum(x["walkable"] for x in v) * 2 >= len(v) for v in by.values()])
    out = {}
    for r in face(rows, 1):
        x = cell(frames[(r["run"], r["state"])], r["row"], r["col"]).astype(np.int16).ravel()
        share = (E == x).mean(1); i = int(share.argmax())
        out[key(r)] = bool(lab[i]) if share[i] >= 0.75 else None
    return {"1": (1, out)}


def b2(rows, frames):
    fit = fit_rows(rows)
    f = lambda r: cell(frames[(r["run"], r["state"])], r["row"], r["col"]).astype(np.float32).ravel() / 255
    ev = face(rows, 1)
    p = logreg(np.stack([f(r) for r in fit]), np.array([r["walkable"] for r in fit], np.float32), np.stack([f(r) for r in ev]))
    return {"1": (1, dict(zip([key(r) for r in ev], map(bool, p))))}


# ---- learned arms (fit-run truth, held-out test) ----
def logreg(X, y, Xe, steps=800, lr=0.05):
    import torch
    X, y, Xe = torch.as_tensor(X), torch.as_tensor(y), torch.as_tensor(Xe)
    mu, sd = X.mean(0, keepdim=True), X.std(0, keepdim=True) + 1e-6
    w, b = torch.zeros(X.shape[1], 1, requires_grad=True), torch.zeros(1, requires_grad=True)
    opt = torch.optim.Adam([w, b], lr=lr); Xs, ys = (X - mu) / sd, y.unsqueeze(1)
    for _ in range(steps):
        opt.zero_grad(); torch.nn.functional.binary_cross_entropy_with_logits(Xs @ w + b, ys).backward(); opt.step()
    with torch.no_grad(): return ((Xe - mu) / sd @ w + b > 0).squeeze(1).numpy()


def tiny(X, y, Xe, steps=300, lr=1e-3, seed=0):
    """The player's net, from scratch: 48 px in, one logit out (player.eyes holds the layers the player ships)."""
    import torch
    from player.eyes import net as build
    torch.manual_seed(seed)
    net = build(seed)
    assert sum(p.numel() for p in net.parameters()) < 100_000
    X, y, Xe = torch.as_tensor(X), torch.as_tensor(y), torch.as_tensor(Xe)
    mu, sd = X.mean(), X.std() + 1e-6
    opt = torch.optim.Adam(net.parameters(), lr=lr)
    Xs, ys = (X - mu) / sd, y.unsqueeze(1)
    for _ in range(steps):
        for i in range(0, len(Xs), 128):
            opt.zero_grad(); torch.nn.functional.binary_cross_entropy_with_logits(net(Xs[i:i + 128]), ys[i:i + 128]).backward(); opt.step()
    with torch.no_grad(): return (net((Xe - mu) / sd) > 0).squeeze(1).numpy()


def train_all(rows, make_X, train):
    """Q1, Q2 and Q3 on the fit run, plus Q1 again on 200 random fit cells."""
    fit = fit_rows(rows); out = {}
    for q in (1, 2, 3):
        ev = face(rows, q)
        p = train(make_X(fit), np.array([TRUTH[q](r) for r in fit], np.float32), make_X(ev))
        out[str(q)] = (q, dict(zip([key(r) for r in ev], map(bool, p))))
    rng = np.random.default_rng(0); small = [fit[i] for i in rng.choice(len(fit), 200, replace=False)]
    ev = face(rows, 1)
    p = train(make_X(small), np.array([r["walkable"] for r in small], np.float32), make_X(ev))
    out["1-200"] = (1, dict(zip([key(r) for r in ev], map(bool, p))))
    return out


def l1(rows, frames):
    f = lambda r: patch(frames[(r["run"], r["state"])], r["row"], r["col"]).astype(np.float32)[None] / 255
    return train_all(rows, lambda rs: np.stack([f(r) for r in rs]), tiny)


def _png(image):
    import io
    buf = io.BytesIO(); image.save(buf, "PNG"); return buf.getvalue()


def _vec(out, torch):
    """One embedding row per image, whatever shape the frozen model's output takes."""
    if isinstance(out, torch.Tensor): return out
    for name in ("pooler_output", "image_embeds"):
        if getattr(out, name, None) is not None: return getattr(out, name)
    return out.last_hidden_state.mean(1)


def frozen(model_id, tag, frames):
    """Frozen image embeddings of the 48-px patches (upscaled to 224 nearest-neighbour), cached on disk by image bytes."""
    path = CACHE / f"emb_{tag}.pkl"
    cache = pickle.loads(path.read_bytes()) if path.exists() else {}
    model = {}

    def encode(blobs):
        import io
        import torch
        from transformers import AutoImageProcessor, AutoModel
        if not model:
            dev = "cuda" if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] > 2 ** 30 else "cpu"
            proc = AutoImageProcessor.from_pretrained(model_id)
            model.update(dev=dev, proc=proc, net=AutoModel.from_pretrained(model_id, dtype=torch.float32).eval().to(dev))
        with torch.no_grad():
            for i in range(0, len(blobs), 32):
                part = [Image.open(io.BytesIO(b)) for b in blobs[i:i + 32]]
                b = model["proc"](images=part, return_tensors="pt", do_resize=False)["pixel_values"].to(model["dev"])
                v = _vec(model["net"].get_image_features(pixel_values=b) if hasattr(model["net"], "get_image_features") else model["net"](pixel_values=b), torch)
                yield v.float().cpu().numpy()

    def feats(rs):
        blobs = [_png(Image.fromarray(patch(frames[(r["run"], r["state"])], r["row"], r["col"])).convert("RGB").resize((224, 224), Image.NEAREST)) for r in rs]
        hashes = [hashlib.blake2b(b, digest_size=12).hexdigest() for b in blobs]
        todo = [h for h in dict.fromkeys(hashes) if h not in cache]
        if todo:
            CACHE.mkdir(parents=True, exist_ok=True)
            by = {hashlib.blake2b(b, digest_size=12).hexdigest(): b for b in blobs}
            for i, chunk in enumerate(encode([by[h] for h in todo])):
                for h, v in zip(todo[i * 32:(i + 1) * 32], chunk): cache[h] = v
            path.write_bytes(pickle.dumps(cache))
        return np.stack([cache[h] for h in hashes])
    return feats


def l2(rows, frames): return train_all(rows, frozen("google/siglip2-base-patch16-224", "siglip2", frames), logreg)


def l3(rows, frames): return train_all(rows, frozen("facebook/dinov2-small", "dinov2", frames), logreg)


# ---- vision arms (zero training, Q1) ----
def look_order(rows):
    """Distinct held-out looks, unseen in the fit run first, capped at CAP."""
    seen, unseen = {}, {}
    for r in face(rows, 1): (seen if r["seen_in_fit"] else unseen).setdefault(r["look"], r)
    return (list(unseen) + [l for l in seen if l not in unseen])[:CAP], unseen


def look_images(rows, frames):
    out = {}
    for r in face(rows, 1): out.setdefault(r["look"], (r, Image.fromarray(cell(frames[(r["run"], r["state"])], r["row"], r["col"]))))
    return out


def yes_no(text):
    """The first whole-word yes (True) or no (False) in a reply, else None."""
    found = __import__("re").search(r"\b(yes|no)\b", text.lower())
    return None if found is None else found.group(1) == "yes"


def boxed(p):
    """The 48-px patch upscaled 6x with a red box around the centre cell."""
    img = Image.fromarray(p).convert("RGB").resize((288, 288), Image.NEAREST)
    ImageDraw.Draw(img).rectangle([96, 96, 191, 191], outline=(255, 0, 0), width=3)
    return img


ASK = 'The red box marks one tile of a top-down Game Boy game. Can the player character walk onto the tile inside the box? Answer {"walk": "yes"} or {"walk": "no"}.'
SCHEMA = {"type": "object", "required": ["walk"], "properties": {"walk": {"enum": ["yes", "no"]}}}


class Timed:
    """The warm model behind a counter of the seconds its replies took (a cached reply keeps its own measurement)."""

    def __init__(self, model): self.model, self.ms = model, 0.0

    def ask(self, *args, **kwargs):
        reply = self.model.ask(*args, **kwargs); self.ms += reply.ms; return reply


def v0(rows, frames):
    """Today's call: label_looks names a numbered sheet of 16-px tiles; WALK kinds count as walkable."""
    from agent.model import Ollama
    from player.teacher import label_looks
    model = Timed(Ollama("gemma4:e4b-it-q4_K_M", cache_dir=CACHE / "calls"))
    order, _ = look_order(rows); img = look_images(rows, frames); ans = {}
    for i in range(0, len(order), 8):
        chunk = order[i:i + 8]
        got = label_looks(model, {look: img[look][1] for look in chunk})
        for look in chunk: ans[look] = (got[look] in WALK) if look in got else None
    return {"1": (1, {key(r): ans.get(r["look"]) for r in face(rows, 1)}), "_seconds": model.ms / 1000}


def v1(rows, frames):
    """The same model on the 48-px patch with the centre cell boxed, strict JSON yes/no."""
    from agent.model import Ollama
    model = Timed(Ollama("gemma4:e4b-it-q4_K_M", cache_dir=CACHE / "calls"))
    order, _ = look_order(rows); img = look_images(rows, frames); ans = {}
    for look in order:
        r = img[look][0]
        data = getattr(model.ask("You answer about one picture.", ASK, [boxed(patch(frames[(r["run"], r["state"])], r["row"], r["col"]))], SCHEMA, role="eyes"), "data", None)
        ans[look] = (data or {}).get("walk") == "yes" if isinstance(data, dict) and data.get("walk") in ("yes", "no") else None
    return {"1": (1, {key(r): ans.get(r["look"]) for r in face(rows, 1)}), "_seconds": model.ms / 1000}


def answer_cache(arm):
    """One answer per (image, prompt), on disk by image bytes: the first run pays, every rerun does not."""
    path = CACHE / f"ans_{arm}.json"
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def ask(image, prompt, run):
        h = hashlib.blake2b(_png(image) + prompt.encode(), digest_size=12).hexdigest()
        if h not in cache:
            CACHE.mkdir(parents=True, exist_ok=True)
            started = time.perf_counter(); text = str(run())
            cache[h] = {"text": text, "ms": (time.perf_counter() - started) * 1000}
            path.write_text(json.dumps(cache), encoding="utf-8")
        return cache[h]["text"], cache[h]["ms"]
    return ask


def v2(rows, frames):
    """moondream2 on CPU (the GPU's spare memory is left to the warm model): the V1 picture and question."""
    import torch
    from transformers import AutoModelForCausalLM
    model = _pretrained(AutoModelForCausalLM, "vikhyatk/moondream2").eval().to(_device(torch))
    ask = answer_cache("V2")
    order, _ = look_order(rows); img = look_images(rows, frames); ans, ms = {}, 0.0
    for look in order:
        r = img[look][0]
        pic = boxed(patch(frames[(r["run"], r["state"])], r["row"], r["col"]))
        text, took = ask(pic, ASK, lambda pic=pic: (lambda d: d.get("answer", "") if isinstance(d, dict) else d)(model.query(pic, ASK)))
        ms += took; ans[look] = yes_no(text)
    return {"1": (1, {key(r): ans.get(r["look"]) for r in face(rows, 1)}), "_seconds": ms / 1000}


def _device(torch):
    """The GPU only when a gigabyte is free there; the warm model is never evicted for this."""
    return "cuda" if torch.cuda.is_available() and torch.cuda.mem_get_info()[0] > 2 ** 30 else "cpu"


def _pretrained(cls, model_id):
    """float32 weights under transformers 4 (`torch_dtype`) and 5 (`dtype`)."""
    for kw in ({"dtype": "float32"}, {"torch_dtype": "float32"}):
        try: return cls.from_pretrained(model_id, trust_remote_code=True, **kw)
        except TypeError: continue


def v3(rows, frames):
    """Florence-2 object detection on the whole frame at 4x; a cell counts as a sprite when a "person" box covers its centre."""
    import torch
    from transformers import AutoModelForCausalLM, AutoProcessor
    dev = _device(torch)
    model = _pretrained(AutoModelForCausalLM, "microsoft/Florence-2-base").eval().to(dev)
    proc = AutoProcessor.from_pretrained("microsoft/Florence-2-base", trust_remote_code=True)
    ask = answer_cache("V3")
    out, ms = {}, 0.0
    for (run, s_), frame in frames.items():
        if run not in HELD: continue
        pic = Image.fromarray(frame).convert("RGB").resize((640, 576), Image.NEAREST)

        def detect(pic=pic):
            inputs = proc(text="<OD>", images=pic, return_tensors="pt")
            inputs = {k: v.to(dev) if hasattr(v, "to") else v for k, v in inputs.items()}
            with torch.no_grad():
                ids = model.generate(**inputs, max_new_tokens=256)
            return proc.batch_decode(ids, skip_special_tokens=False)[0]

        text, took = ask(pic, "<OD>", detect); ms += took
        found = proc.post_process_generation(text, task="<OD>", image_size=(640, 576))["<OD>"]
        boxes = [b for b, label in zip(found["bboxes"], found["labels"]) if "person" in label.lower()]
        for rr in range(9):
            for c in range(10):
                cx, cy = (c * CELL + CELL / 2) * 4, (rr * CELL + CELL / 2) * 4
                out[(run, s_, rr, c)] = any(x0 <= cx <= x1 and y0 <= cy <= y1 for x0, y0, x1, y1 in boxes)
    return {"2": (2, {key(r): out.get(key(r)) for r in face(rows, 2)}), "_seconds": ms / 1000}


def v4(rows, frames):
    """Apple FastVLM (smallest): the V1 picture and question."""
    from transformers import AutoModelForCausalLM
    model = _pretrained(AutoModelForCausalLM, "apple/FastVLM-0.5B").eval()
    tok = __import__("transformers").AutoTokenizer.from_pretrained("apple/FastVLM-0.5B", trust_remote_code=True)
    ask = answer_cache("V4")
    order, _ = look_order(rows); img = look_images(rows, frames); ans, ms = {}, 0.0
    for look in order:
        r = img[look][0]
        pic = boxed(patch(frames[(r["run"], r["state"])], r["row"], r["col"]))
        prompt = tok.apply_chat_template([{"role": "user", "content": "<image>\n" + ASK}], add_generation_prompt=True)
        text, took = ask(pic, ASK, lambda pic=pic, prompt=prompt: model.generate(prompt, pic))
        ms += took; ans[look] = yes_no(text)
    return {"1": (1, {key(r): ans.get(r["look"]) for r in face(rows, 1)}), "_seconds": ms / 1000}


ARMS = {"B0": b0, "B1": b1, "B2": b2, "L1": l1, "L2": l2, "L3": l3, "V0": v0, "V1": v1, "V2": v2, "V3": v3, "V4": v4}
ROWS = []


def table():
    files = sorted(RESULTS.glob("*.json"))
    print(f"{'arm':5} {'q':6} {'n':>5} {'acc':>6} {'f1':>6} {'cov':>5} {'FW':>4} {'FF':>4} | {'unseen n':>8} {'acc':>6} {'f1':>6} {'pos':>4} | {'ms/frame':>8} {'gpu MB':>6}")
    for path in files:
        d = json.loads(path.read_text(encoding="utf-8"))
        for label, m in d["metrics"].items():
            a, u = m["all"], m["unseen"]
            print(f"{d['arm']:5} {label:6} {a['n']:5} {str(a['acc']):>6} {str(a['f1']):>6} {a['coverage']:5} {a.get('false_walls', ''):>4} {a.get('false_floors', ''):>4} | "
                  f"{u['n']:8} {str(u['acc']):>6} {str(u['f1']):>6} {u['pos']:4} | {d['ms_frame']:8} {str(d['gpu_mb']):>6}")


def main(argv):
    global ROWS
    ROWS, frames = load()
    for name in argv or list(ARMS):
        path = RESULTS / f"{name}.json"
        if path.exists(): print(f"{name}: cached", flush=True); continue
        started = time.perf_counter()
        try:
            import torch
            torch.cuda.reset_peak_memory_stats() if torch.cuda.is_available() else None
        except Exception: pass
        try:
            results = ARMS[name](ROWS, frames)
        except Exception as error:
            print(f"{name}: FAILED {type(error).__name__}: {str(error)[:300]}", flush=True)
            continue
        gpu = None
        try:
            import torch
            gpu = int(torch.cuda.max_memory_allocated() / 2 ** 20) if torch.cuda.is_available() else None
        except Exception: pass
        seconds = results.pop("_seconds", None) or time.perf_counter() - started
        print(json.dumps({k: v for k, v in evaluate(name, results, seconds, asked=len(look_order(ROWS)[0]) if name.startswith("V") and name != "V3" else None, gpu_mb=gpu).items() if k != "metrics"}), flush=True)
    table()


if __name__ == "__main__": main(sys.argv[1:])
