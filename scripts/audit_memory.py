"""Score recorded memory against RAM truth, without starting an emulator."""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.memory import Looks, _actor, _is_exit
from scripts.eval_run import _entity_duplicates, _tile_metrics, map_id


def _runs_root():
    return Path(os.getenv("AVATAR_RUNS", "runs"))


LOOKS = _runs_root() / "looks" / "pokemon_red.jsonl"
CORPUS = ["m1_r17_boot", "m1_r29_memory", "m1_r34_route", "m1_r35_heading", "m1_r36_boot", "m1_r37_boot", "m1_r38_boot", "m1_r39_boot"]
RELATIVE = re.compile(r"\b(north|south|east|west|top|bottom|left|right|upper|lower)\b", re.I)


def _jsonl(path):
    try:
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


def _mid(row):
    value = row.get("map")
    return map_id(value) if value is not None else None


def _pair_truth(trace, truth):
    return {r.get("step"): truth.get((r.get("step") or 0) + 1, {}) for r in trace}


def _m1(trace, paired):
    places = defaultdict(Counter)
    for row in trace:
        pid, actual = row.get("next_place") or row.get("place"), paired.get(row.get("step"), {})
        mid = _mid(actual)
        if row.get("screen") == "world" and pid and mid:
            places[pid][mid] += 1
    mixed = {p: dict(c) for p, c in sorted(places.items()) if len(c) > 1}
    splits = Counter(mid for counts in places.values() for mid in counts)
    total = sum(row.get("screen") == "world" and _mid(paired.get(row.get("step"), {})) is not None for row in trace)
    pure = sum(max(c.values()) for c in places.values())
    outdoor_merge = any(
        before.get("screen") == after.get("screen") == "world"
        and (before.get("next_place") or before.get("place")) == (after.get("next_place") or after.get("place"))
        and _mid(paired.get(before.get("step"), {})) != _mid(paired.get(after.get("step"), {}))
        and not after.get("scene_cut")
        for before, after in zip(sorted(trace, key=lambda r: r.get("step", -1)),
                                 sorted(trace, key=lambda r: r.get("step", -1))[1:]))
    return {"purity": pure / total if total else None, "mixed": mixed,
            "splits": dict(sorted(splits.items())),
            "outdoor_merge": outdoor_merge,
            "majority": {p: min(((-n, mid) for mid, n in c.items()))[1] for p, c in places.items()},
            "map_counts": {p: dict(c) for p, c in places.items()}, "steps": total}


def _m2(trace, truth):
    # Reuse the evaluator's visit pairing and input validation; modal offsets below
    # replace its first-sample baseline as required by this audit.
    reference_visits = _tile_metrics(trace, truth)["visits"]
    reference_keys = {(r["place"], r["map"], r["visit"]) for r in reference_visits}
    samples, visits, previous = defaultdict(list), Counter(), None
    for row in trace:
        pid = row.get("next_place") or row.get("place")
        actual = truth.get((row.get("step") or 0) + 1, {})
        mid = _mid(actual)
        key = pid, mid
        if key != previous:
            visits[key] += 1
            previous = key
        tile = row.get("tile")
        if row.get("screen") != "world" or not mid or not pid or not isinstance(tile, (list, tuple)) or len(tile) != 2:
            continue
        try:
            offset = (int(actual["x"]) - int(tile[0]), int(actual["y"]) - int(tile[1]))
        except (KeyError, TypeError, ValueError):
            continue
        samples[(pid, mid, visits[key])].append(offset)
    total = drift = jumps = 0
    detail = []
    for (pid, mid, visit), offsets in samples.items():
        if (pid, mid, visit) not in reference_keys:
            continue
        mode = Counter(offsets).most_common(1)[0][0]
        drift += sum(o != mode for o in offsets)
        jumps += sum(a != b for a, b in zip(offsets, offsets[1:]))
        total += len(offsets)
        detail.append({"place": pid, "map": mid, "visit": visit, "offset": list(mode), "steps": len(offsets),
                       "drift": sum(o != mode for o in offsets), "jumps": sum(a != b for a, b in zip(offsets, offsets[1:]))})
    return {"drift_rate": drift / total if total else None, "drift_steps": drift, "steps": total,
            "jumps": jumps, "visits": detail}


def _sprites(truth):
    result = []
    for sprite in truth.get("sprites", []) or []:
        if sprite.get("slot") == 0:
            continue
        try:
            result.append((int(sprite["x"]) // 16, (int(sprite["y"]) + 4) // 16))
        except (KeyError, TypeError, ValueError):
            continue
    return result


def _entities(row):
    return row.get("entities") or (row.get("perception") or {}).get("entities") or []


def _m3(trace, truth, mem_dir):  # perception is taken before the action, so compare with the same step's truth
    world_steps = phantom = missed = 0
    ghost_options = ghost_chosen = 0
    last_seen = {}
    for row in trace:
        step = row.get("step")
        actual = truth.get(step, {})
        current_map = _mid(actual)
        if row.get("screen") != "world":
            for ent in _entities(row):
                if ent.get("id"):
                    last_seen[ent["id"]] = (step, current_map)
            continue
        if not actual:
            continue
        world_steps += 1
        beliefs = []
        for ent in _entities(row):
            if not _actor(ent):
                continue
            at = ent.get("at")
            if isinstance(at, (list, tuple)) and len(at) == 2:
                try:
                    beliefs.append((int(float(at[0]) * 10), int(float(at[1]) * 9)))
                except (TypeError, ValueError):
                    pass
        sprites = _sprites(actual)
        phantom += sum(not any(max(abs(x-a), abs(y-b)) <= 1 for a, b in sprites) for x, y in beliefs)
        missed += sum(not any(max(abs(sx-bx), abs(sy-by)) <= 1 for bx, by in beliefs) for sx, sy in sprites)
        for ent in _entities(row):
            if ent.get("id"):
                last_seen[ent["id"]] = (step, current_map)
        choice = row.get("option") if isinstance(row.get("option"), dict) else {}
        chosen_label = str(choice.get("label", ""))
        options = row.get("options")
        if not isinstance(options, list):
            options = [choice] if choice else []
        for option in options:
            label = str(option.get("label", ""))
            if "not on screen" not in label.casefold():
                continue
            action = (row.get("act") or {}).get("action") or {}
            selected = bool(choice) and ((option.get("n") is not None and option.get("n") == choice.get("n")) or
                                         label == chosen_label)
            target = ((option.get("action") or {}).get("thing") or (option.get("action") or {}).get("go_to") or
                      option.get("target") or option.get("thing") or option.get("id"))
            if selected:
                target = target or (row.get("choice") or {}).get("target") or action.get("go_to")
            target = str(target or "").removeprefix("thing:")
            seen = last_seen.get(target)
            if not target or seen is None:
                continue
            seen_step, last_map = seen
            if isinstance(step, int) and seen_step < step and last_map is not None and current_map is not None and last_map != current_map:
                ghost_options += 1
                chosen = (row.get("choice") or {}).get("target") or action.get("go_to")
                selected |= bool(chosen) and str(chosen).removeprefix("thing:") == target
                ghost_chosen += int(selected)
    return {"phantom": phantom, "phantom_rate": phantom / world_steps if world_steps else None,
            "missed": missed, "missed_rate": missed / world_steps if world_steps else None,
            "world_steps": world_steps, "ghost_options": ghost_options, "ghost_chosen": ghost_chosen,
            "unselected_options_unavailable": any(isinstance(r.get("options"), int) for r in trace)}


def _category(kind):
    if _actor({"kind": kind}):
        return "actor"
    return "exit" if _is_exit(kind, None) else "static"


def _m4(trace, mem_dir):
    names, kinds = defaultdict(set), defaultdict(set)
    for row in trace:
        for ent in _entities(row):
            if not ent.get("id"):
                continue
            names[ent["id"]].add(str(ent.get("name") or ""))
            kinds[ent["id"]].add(str(ent.get("kind") or ""))
    last = {}
    for row in _jsonl(mem_dir / "entities.jsonl"):
        if row.get("id"):
            last[row["id"]] = row
    kind_flips = sorted(i for i, values in kinds.items() if len(values) > 1)
    category_flips = sorted(i for i in kind_flips if len({_category(k) for k in kinds[i]}) > 1)
    synonym_churn = sorted(i for i in kind_flips if i not in category_flips)
    name_flips = sorted(i for i, values in names.items() if len(values) > 1)
    relative = sorted(i for i, r in last.items() if RELATIVE.search(f"{r.get('name', '')} {r.get('kind', '')}"))
    return {"kind_flips": kind_flips, "category_flips": category_flips, "synonym_churn": synonym_churn,
            "name_flips": name_flips, "relative_names": relative,
            "headline": len(category_flips) + len(relative)}


def _m5(trace, truth, mem_dir):
    rows = sorted(truth.values(), key=lambda r: r.get("step", -1))
    trace_at = {r.get("step"): r for r in trace}
    crossings = []
    for before, after in zip(rows, rows[1:]):
        if _mid(before) is None or _mid(after) is None or _mid(before) == _mid(after):
            continue
        row = trace_at.get(before.get("step")) or trace_at.get((before.get("step") or 0) - 1) or {}
        src, dst = row.get("place"), row.get("next_place") or row.get("place")
        crossings.append({"step": row.get("step"), "from": _mid(before), "to": _mid(after), "place": src,
                          "destination": dst, "changed": src != dst, "cut": bool(row.get("scene_cut"))})
    places = defaultdict(Counter)
    paired = _pair_truth(trace, truth)
    for row in trace:
        if row.get("screen") == "world":
            pid = row.get("next_place") or row.get("place")
            if pid and _mid(paired.get(row.get("step"), {})):
                places[pid][_mid(paired[row.get("step")])] += 1
    majority = {p: min(((-n, mid) for mid, n in counts.items()))[1] for p, counts in places.items()}
    missed = [c for c in crossings if not c["changed"]]
    wrong = [c for c in crossings if majority.get(c["destination"]) not in (None, c["to"])]
    crossing_rows = [r for r in _jsonl(mem_dir / "crossings.jsonl") if r.get("id")]
    keys = {r["id"] for r in crossing_rows}
    key_maps = defaultdict(set)
    for crossing in crossings:
        row = trace_at.get(crossing.get("step"), {})
        exit_tile = row.get("exit_key")
        if isinstance(exit_tile, (list, tuple)) and len(exit_tile) == 2 and row.get("place"):
            target_place = str(crossing.get("destination") or "")
            key = f"{row['place']}@{int(exit_tile[0])},{int(exit_tile[1])}>{target_place}"
        else:
            key = row.get("unseen_crossing")
        candidates = [key] if key in keys else []
        if not candidates:
            tile = row.get("tile")
            if row.get("place") and isinstance(tile, (list, tuple)) and len(tile) == 2:
                prefix = f"{row['place']}@{int(tile[0])},{int(tile[1])}>"
                candidates = [key for key in keys if key.startswith(prefix)]
        for key in candidates:
            key_maps[key].add(crossing["to"])
    for row in crossing_rows:
        step = row.get("last", row.get("step"))
        actual = truth.get(step + 1) if isinstance(step, int) else None
        if actual and _mid(actual) is not None:
            key_maps[row["id"]].add(_mid(actual))
    inconsistent = {k: sorted(v) for k, v in key_maps.items() if len(v) > 1}
    return {"seen": sum(c["changed"] for c in crossings), "missed": len(missed),
            "cut": sum(c["cut"] for c in missed), "seamless": sum(not c["cut"] for c in missed),
            "wrong_dest": len(wrong), "inconsistent": inconsistent, "crossings": crossings,
            "headline": len(missed) + len(wrong)}


def _m6(notebook, truth, majority):
    rows = notebook.get("text", []) if isinstance(notebook, dict) else []
    truth_by_step = truth
    misfiled = []
    for row in rows:
        step, place = row.get("step"), row.get("place")
        actual = truth_by_step.get(step, {})
        if place in majority and _mid(actual) is not None and majority[place] != _mid(actual):
            misfiled.append({"step": step, "place": place, "truth_map": _mid(actual), "place_map": majority[place]})
    return {"misfiled": len(misfiled), "texts": len(rows), "share": len(misfiled) / len(rows) if rows else None,
            "examples": misfiled}


def score_records(trace, truth_rows, mem_dir, notebook=None):
    truth = {r.get("step"): r for r in truth_rows if r.get("step") is not None}
    paired = _pair_truth(trace, truth)
    m1 = _m1(trace, paired)
    result = {"M1": m1, "M2": _m2(trace, truth), "M3": _m3(trace, truth, mem_dir),
              "M4": _m4(trace, mem_dir), "M5": _m5(trace, truth, mem_dir),
              "M6": _m6(notebook or {}, truth, m1["majority"])}
    return result


def score_run(name, root):
    run = _runs_root() / name
    trace, truth = _jsonl(run / "trace.jsonl"), _jsonl(run / "truth.jsonl")
    try:
        notebook = json.loads((run / "memory" / "notebook.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        notebook = {}
    result = score_records(trace, truth, run / "memory", notebook)
    result["run"] = name
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def _load_replay():
    """The replay engine. It needs agent.loop, agent.act and scripts.eval_act, so it is built on first use: score and parity never import them."""
    if "replay_run" in globals():
        return
    from agent.act import Act
    from agent.loop import Loop
    from agent.model import Reply, parse_json
    from scripts import eval_act

    class AuditReplay(eval_act.Replay):
        """eval_act replay with recorded perception fallback and a hard HTTP guard."""

        def __init__(self, recording, out, *, calls, last, counter, keys=True):
            self.perceptions = defaultdict(list)
            self.perception_cursor = Counter()
            for row in calls:
                if row.get("role") == "perceiver":
                    self.perceptions[row.get("step")].append(row)
            self.perception_fallbacks = self.extra_looks = 0
            self.resyncs = []
            self._recorded_truth = {r["step"]: r for r in _jsonl(recording.copy / "truth.jsonl") if isinstance(r.get("step"), int)}
            self.audit_truth, self.audit_presses = [], []
            super().__init__(recording, out, cases=range(1, last + 1), counter=counter)
            self.by_option, self.keys_mode = True, keys
            self.stop_when = lambda step, row: self.drift["presses"] == step

        def _post(self, payload):
            self.counter["requests"] += 1
            raise eval_act.OmAbort("HTTP blocked by memory audit")

        def ask(self, system, user, images=(), schema=None, *, role=""):
            if role == "perceiver":
                step = self.step
                index = self.perception_cursor[step]
                self.perception_cursor[step] += 1
                key = self.real._key(system, user, images, schema)
                if not (eval_act.MODEL_CACHE / f"{key}.json").is_file():
                    rows = self.perceptions.get(step, [])
                    if index >= len(rows):  # today's code looked once more than the recording: the next recorded look shows the same screen
                        rows, index = self.perceptions.get(step + 1, []) or rows, 0 if self.perceptions.get(step + 1) else len(rows) - 1
                        self.extra_looks += 1
                    if not rows:
                        raise eval_act.OmAbort(f"no recorded perceiver response at step {step}")
                    raw = rows[index].get("response")
                    data = raw if isinstance(raw, dict) else parse_json(str(raw or ""))
                    if not isinstance(data, dict):  # the recording got a broken reply here too; the loop retries and the cursor serves the retry
                        data = None
                    self.perception_fallbacks += 1
                    self.misses += 1
                    self.miss_steps.append(step)
                    return Reply(str(raw or json.dumps(data)), data, 0.0, None, None)  # data None: the loop asks again
            return super().ask(system, user, images, schema, role=role)

        def _act(self, model, perception, focus, options, buttons, controls):
            """Keys mode: press the recorded keys through the free-buttons option, so memory folds the real moves.
            Exit "via" attribution then comes from those free-button presses. Otherwise the parent's option matching."""
            keys = self.rec.presses.get(self.step, [])
            option = next((o for o in options if o.get("tool") == "buttons"), None)
            if not self.keys_mode or not keys or option is None:
                return super()._act(model, perception, focus, options, buttons, controls)
            self.options_now = options
            if self.step in self.cases:
                self.found[self.step] = {"options": options, "perception": perception, "act": None, "prompt": "", "exits": self._exits_now(perception)}
            return Act(action={"buttons": list(keys)}, text=None, why="audit replay: recorded keys", option=option["n"])

        def _env(self):
            env = super()._env()
            self.audit_truth.append({"step": 1, **eval_act.truth_read(env)})
            return env

        def _check(self, step, row, keys, mem):
            super()._check(step, row, keys, mem)
            truth = eval_act.truth_read(self.env)
            state = self.rec.copy / "checkpoint" / f"{step:06d}" / "pyboy.state"
            recorded = self._recorded_truth.get(step + 1)
            # a live run's timing is not reproducible; snap the game back to the recording at its next checkpoint once it drifts
            if recorded and state.is_file() and (truth["map"], truth["x"], truth["y"]) != (recorded["map"], recorded["x"], recorded["y"]):
                self.env.load(str(state)); self.resyncs.append(step); truth = eval_act.truth_read(self.env)
            self.audit_truth.append({"step": step + 1, **truth})
            self.audit_presses.append({"step": step, "keys": list(keys)})


    def _loop_with_looks(out):
        """eval_act builds Loop without looks; run_agent passes them, and option matching needs them."""
        return lambda env, model, mem, game: Loop(env, model, mem, game, looks=_copy_looks(out))


    def replay_run(name, to=None, choices=False):
        recording = eval_act.stage(name)
        trace_rows = _jsonl(recording.copy / "trace.jsonl")
        recorded_steps = sorted(r["step"] for r in trace_rows if isinstance(r.get("step"), int))
        last = min(to, max(recorded_steps, default=0)) if to is not None else max(recorded_steps, default=0)
        calls = _jsonl(recording.copy / "calls.jsonl")
        out = Path(".tmp/audit/replay") / name
        counter, budget_before = {"requests": 0}, eval_act._budget()
        replay = AuditReplay(recording, out, calls=calls, last=last, counter=counter, keys=not choices)
        import agent.loop as loop_mod
        real_loop, eval_act.Loop = eval_act.Loop, _loop_with_looks(out)
        real_seq, loop_mod.press_seq = loop_mod.press_seq, (loop_mod.press_seq if choices else _press_all)
        stopped = None
        try:
            replay.run(last)
        except eval_act.OmAbort as error:  # the replay ends here; what ran is still scored
            stopped = str(error)
        finally:
            eval_act.Loop, loop_mod.press_seq = real_loop, real_seq
        trace = _jsonl(out / "trace.jsonl")
        truth = replay.audit_truth
        (out / "truth.jsonl").write_text("".join(json.dumps(r) + "\n" for r in truth), encoding="utf-8")
        (out / "presses.jsonl").write_text("".join(json.dumps(r) + "\n" for r in replay.audit_presses), encoding="utf-8")
        try:
            notebook = json.loads((out / "memory" / "notebook.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            notebook = {}
        result = score_records(trace, truth, out / "memory", notebook)
        result["run"] = name
        baseline = score_run(name, Path(".tmp/audit"))
        metric_names = {"M1": "purity", "M2": "drift_rate", "M3": "ghost_chosen", "M4": "headline",
                        "M5": "headline", "M6": "share"}
        differences = {metric: (result[metric][key] - baseline[metric][key]
                                if isinstance(result[metric][key], (int, float)) and
                                isinstance(baseline[metric][key], (int, float)) else None)
                       for metric, key in metric_names.items()}
        denominator = sum(step <= last for step in recorded_steps)
        summary = {"run": name, "mode": "choices" if choices else "keys", "coverage": len(replay.rows) / denominator if denominator else None,
                   "replayed_steps": len(replay.rows), "recorded_steps": denominator,
                   "perception_fallbacks": replay.perception_fallbacks, "extra_looks": replay.extra_looks, "resyncs": replay.resyncs, "stopped": stopped, "requests": counter["requests"],
                   "press_divergence": replay.drift["presses"], "headline_differences": differences,
                   "ledger_unchanged": budget_before == eval_act._budget(), "scores": result}
        (out / "score.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(f"{name}: mode={summary['mode']} coverage={summary['coverage']} perception_fallbacks={summary['perception_fallbacks']} "
              f"press_divergence={summary['press_divergence']} headline_differences={differences} "
              f"requests={summary['requests']} ledger_unchanged={summary['ledger_unchanged']}")
        return summary


    globals().update(AuditReplay=AuditReplay, eval_act=eval_act, replay_run=replay_run)


_REPLAY_NAMES = {"AuditReplay", "eval_act", "replay_run"}


def __getattr__(name):  # PEP 562: the replay names load on first access
    if name in _REPLAY_NAMES:
        _load_replay()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _copy_looks(out):
    """The recorded looks store copied under out. Looks appends, so the source is only ever read."""
    dst = out / "looks.jsonl"
    if LOOKS.is_file():
        shutil.copyfile(LOOKS, dst)
    return dst


def _press_all(ctx, keys):
    """skills.press_seq without its 8-key cap and early stop: recorded routes ran longer and kept going past bumps."""
    from agent.skills import _result, press
    if not keys: frame = ctx.env.screenshot(); return _result("failed", "no keys", 0, 0, frame, frame)
    results, moves, crossed = [press(ctx, key) for key in keys], [], False
    for r in results:
        moves.extend({**m, "after_cut": True} if crossed and isinstance(m, dict) else m for m in r.moves); crossed |= r.blank_seen
    first, last = results[0], results[-1]
    return _result(last.status, last.reason, sum(r.inputs for r in results), sum(r.calls for r in results), first.before, last.after,
                   blank=any(r.blank_seen for r in results), moves=moves, arrival_frame=next((r.arrival_frame for r in results if r.arrival_frame is not None), None))


PARITY_FACTS = ("position", "collision", "exits", "place", "text", "screen_kind", "characters", "calls_per_step", "novel_frames")
DEFINITIONS = {
    "position": "world steps whose trace tile offset agrees with RAM (the M2 pairing: modal offset per visit)",
    "collision": "checkpoint cells whose look majority outcome (4 directions) agrees with world(env)['passable']; total = cells with an answer, coverage = answered / cells",
    "exits": "chosen exits (choice id is an exit on screen) that led to a scene cut; recall = RAM map changes whose step chose an exit; seen/missed/wrong_dest from M5",
    "place": "M1 purity: world steps whose place is the majority RAM map for that place",
    "text": "text-box steps (RAM text_box) where the perceiver's text equals RAM screen_text after whitespace normalisation; mean_ratio = difflib ratio",
    "screen_kind": "steps where the perceiver screen equals the RAM kind (battle != 0 -> battle, text_box -> dialogue, else world)",
    "characters": "M3 world steps minus phantom beliefs and missed sprites, floored at 0 (one step can hold several mismatches)",
    "calls_per_step": "calls.jsonl rows divided by trace steps; roles counts rows per role",
    "novel_frames": "world frames with a cell look not seen earlier in the run; agree = frames with no novel look; novel and novel_last30 count the rest",
}


def _rate(agree, total):
    return round(agree / total, 6) if total else None


def _squash(text, bare=False):
    """Whitespace-normalised text; `bare` also drops "?" (a RAM glyph with no letter, such as the box border)."""
    text = str(text or "")
    return " ".join((text.replace("?", "") if bare else text).split())


def _reply_data(raw):
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(str(raw or ""))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _cell_hashes(image):
    # The look key of agent/world.py: blake2b of one grey 16 px cell, 10 columns x 9 rows.
    gray = image.convert("L")
    return [hashlib.blake2b(gray.crop((c * 16, r * 16, c * 16 + 16, r * 16 + 16)).tobytes(), digest_size=8).hexdigest()
            for r in range(9) for c in range(10)]


def _look_passable(looks, look):
    # Majority of the look's outcomes over the four directions: True passable, False blocked, None unanswered.
    pooled = Counter()
    for direction in ("UP", "DOWN", "LEFT", "RIGHT"):
        pooled.update(looks.outcomes(look, direction))
    moved = sum(pooled[k] for k in ("moved", "encounter", "cut"))
    blocked = pooled["blocked"]
    return None if not moved and not blocked else moved > blocked


def _collision(run, *, make_env, world, looks, steps=None, said=None, read=None):
    """One emulator, loaded at each checkpoint (every 5 steps; checkpoint N is the state after step N, which the
    perceiver sees at step N+1): the look answer per cell against world(env)['passable'], on world screens only
    (`steps` = {step: perceiver screen}; None keeps every checkpoint). With `said` ({step: perceiver text}) and
    `read`, the "_text" entry compares the perceiver with the RAM text box read now."""
    agree = answered = cells = text_agree = text_total = 0
    ratio = 0.0
    env = make_env()
    try:
        for state in sorted((run / "checkpoint").glob("*/pyboy.state")):
            step = int(state.parent.name) + 1
            env.load(str(state))
            truth = read(env) if read else {}
            if said and truth.get("text_box") and step in said:
                ram, heard = _squash(truth.get("screen_text"), True), _squash(said[step], True)
                text_total += 1
                text_agree += ram == heard
                ratio += difflib.SequenceMatcher(None, heard, ram).ratio()
            if steps is not None and (steps.get(step) != "world" or truth.get("battle") or truth.get("text_box")):
                continue
            passable = world(env)["passable"]
            for index, look in enumerate(_cell_hashes(env.screenshot())):
                cells += 1
                answer = _look_passable(looks, look)
                if answer is None:
                    continue
                answered += 1
                agree += answer == bool(passable[index // 10][index % 10])
    finally:
        env.close()
    return {"agree": agree, "total": answered, "cells": cells,
            "_text": {"agree": text_agree, "total": text_total, "ratio_sum": round(ratio, 9)}}


def live_collision(run, *, make_env=None, world=None, looks=None, steps=None, said=None):
    """Collision and text facts from the emulator and today's looks store; None when there are no checkpoints or truth_pokered.world is missing."""
    if not (run / "checkpoint").is_dir():
        return None
    try:
        from scripts.truth_pokered import read, world as ram_world
    except ImportError:
        return None
    if make_env is None:
        from agent.env_pyboy import PyBoyEnv as make_env
    if looks is None:
        looks = Looks(LOOKS, run.name)  # read only: Looks writes nothing on open
    return _collision(run, make_env=make_env, world=world or ram_world, looks=looks, steps=steps, said=said, read=read)


def _chose_exit(row):
    chosen = (row.get("choice") or {}).get("id")
    return bool(chosen) and any(e.get("id") == chosen and _is_exit(e.get("kind"), e.get("name")) for e in _entities(row))


def parity_facts(run, *, collision=None):
    """Additive counts per fact for one run folder; _finish turns them into rates."""
    trace, calls = _jsonl(run / "trace.jsonl"), _jsonl(run / "calls.jsonl")
    truth = {r.get("step"): r for r in _jsonl(run / "truth.jsonl") if r.get("step") is not None}
    paired, mem = _pair_truth(trace, truth), run / "memory"
    m1, m2, m3, m5 = _m1(trace, paired), _m2(trace, truth), _m3(trace, truth, mem), _m5(trace, truth, mem)
    facts = {"position": {"agree": m2["steps"] - m2["drift_steps"], "total": m2["steps"]},
             "place": {"agree": round((m1["purity"] or 0) * m1["steps"]), "total": m1["steps"]}}
    chosen = [r for r in trace if _chose_exit(r)]
    exit_steps = {r.get("step") for r in chosen}
    facts["exits"] = {"agree": sum(bool(r.get("scene_cut")) for r in chosen), "total": len(chosen),
                      "recall_agree": sum(c["step"] in exit_steps for c in m5["crossings"]), "recall_total": len(m5["crossings"]),
                      "seen": m5["seen"], "missed": m5["missed"], "wrong_dest": m5["wrong_dest"]}
    # The perceiver looked at the frame before action s, which is RAM truth row s (paired truth is the state after s).
    perception = {}
    for row in calls:
        if row.get("role") == "perceiver" and isinstance(row.get("step"), int) and row["step"] not in perception:
            data = _reply_data(row.get("response"))
            if data is not None:
                perception[row["step"]] = data
    kind_agree = kind_total = text_agree = text_total = 0
    ratio_sum = 0.0
    for row in trace:
        step = row.get("step")
        actual = truth.get(step)
        if not actual:
            continue
        ram_kind = "battle" if int(actual.get("battle") or 0) else "dialogue" if actual.get("text_box") else "world"
        kind_total += 1
        kind_agree += row.get("screen") == ram_kind
        data = perception.get(step)
        if actual.get("text_box") and data is not None:
            said, ram = _squash(data.get("text")), _squash(actual.get("screen_text"))
            text_total += 1
            text_agree += said == ram
            ratio_sum += difflib.SequenceMatcher(None, said, ram).ratio()
    facts["screen_kind"] = {"agree": kind_agree, "total": kind_total}
    facts["text"] = {"agree": text_agree, "total": text_total, "ratio_sum": round(ratio_sum, 9)}
    roles = Counter(str(r.get("role")) for r in calls)
    facts["calls_per_step"] = {"agree": sum(roles.values()), "total": len(trace), "roles": dict(roles)}
    facts["characters"] = {"agree": max(0, m3["world_steps"] - m3["phantom"] - m3["missed"]), "total": m3["world_steps"],
                           "phantom": m3["phantom"], "missed": m3["missed"]}
    flags, seen = [], set()
    for row in sorted((r for r in trace if r.get("screen") == "world" and r.get("frame")), key=lambda r: r.get("step") or 0):
        if not (run / row["frame"]).is_file():
            continue
        with Image.open(run / row["frame"]) as image:
            hashes = _cell_hashes(image)
        flags.append(any(h not in seen for h in hashes))
        seen.update(hashes)
    facts["novel_frames"] = {"agree": len(flags) - sum(flags), "total": len(flags), "novel": sum(flags), "novel_last30": sum(flags[-30:])}
    if collision is not None:
        row = collision(run, steps={r.get("step"): r.get("screen") for r in trace}, said={k: v.get("text") for k, v in perception.items()})
        if row is not None:
            facts["text"] = row.pop("_text")
            facts["collision"] = row
    return facts


def _finish(row):
    out = dict(row)
    out["rate"] = _rate(out.get("agree", 0), out.get("total", 0))
    if "cells" in out:
        out["coverage"] = _rate(out["total"], out["cells"])
    if "recall_total" in out:
        out["recall"] = _rate(out["recall_agree"], out["recall_total"])
    if "ratio_sum" in out:
        out["mean_ratio"] = _rate(out.pop("ratio_sum"), out["total"])
    return out


def _merge(raws):
    """Sum the additive counts of several runs (dict values add key by key); no rate is merged."""
    merged = {}
    for raw in raws:
        for fact, row in raw.items():
            bucket = merged.setdefault(fact, {})
            for key, value in row.items():
                if isinstance(value, dict):
                    inner = bucket.setdefault(key, {})
                    for k, v in value.items():
                        inner[k] = inner.get(k, 0) + v
                else:
                    bucket[key] = bucket.get(key, 0) + value
    return merged


def parity_report(names, *, collision=None):
    raw = {name: parity_facts(_runs_root() / name, collision=collision) for name in sorted(names)}
    return {"runs": {n: {f: _finish(r) for f, r in raw[n].items()} for n in raw},
            "corpus": {f: _finish(r) for f, r in _merge([raw[n] for n in raw]).items()}}


def write_parity(report, root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "parity.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = []
    for scope, facts in [*report["runs"].items(), ("corpus", report["corpus"])]:
        lines += [f"## {scope}", "", "| fact | agree | total | rate | detail | definition |", "|---|---:|---:|---:|---|---|"]
        for fact in PARITY_FACTS:
            if fact not in facts:
                continue
            row = facts[fact]
            detail = "; ".join(f"{k}={json.dumps(row[k], sort_keys=True) if isinstance(row[k], dict) else row[k]}"
                               for k in sorted(row) if k not in ("agree", "total", "rate"))
            lines.append(f"| {fact} | {row.get('agree')} | {row.get('total')} | {row.get('rate')} | {detail} | {DEFINITIONS[fact]} |")
        lines.append("")
    text = "\n".join(lines)
    (root / "parity.md").write_text(text, encoding="utf-8")
    return text


def _table(rows):
    print("run                 M1 purity  M2 drift  M3 ghost  M4 flips  M5 exits  M6 filed")
    for r in rows:
        print(f"{r['run']:<20} {r['M1']['purity']!s:<9} {r['M2']['drift_rate']!s:<9} {r['M3']['ghost_chosen']:<9} {r['M4']['headline']:<10} {r['M5']['headline']:<9} {r['M6']['share']!s}")


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="mode", required=True)
    score = sub.add_parser("score")
    score.add_argument("runs", nargs="*")
    score.add_argument("--corpus", action="store_true")
    parity = sub.add_parser("parity")
    parity.add_argument("runs", nargs="*")
    parity.add_argument("--corpus", action="store_true")
    replay = sub.add_parser("replay")
    replay.add_argument("run")
    replay.add_argument("--to", type=int)
    replay.add_argument("--choices", action="store_true", help="match recorded options instead of pressing recorded keys")
    args = parser.parse_args(argv)
    if args.mode == "parity":
        names = sorted(set(args.runs) | (set(CORPUS) if args.corpus else set()))
        if not names:
            parser.error("parity needs RUNS or --corpus")
        print(write_parity(parity_report(names, collision=live_collision), Path(".tmp/audit")))
    elif args.mode == "score":
        names = CORPUS if args.corpus else args.runs
        root = Path(".tmp/audit")
        rows = [score_run(name, root) for name in names]
        _table(rows)
        if args.corpus and rows:
            headlines = {"M1": "purity", "M2": "drift_rate", "M3": "ghost_chosen", "M4": "headline", "M5": "headline", "M6": "share"}
            lines = ["| run | M1 purity | M2 drift | M3 ghost | M4 names | M5 exits | M6 filed |", "|---|---:|---:|---:|---:|---:|---:|"]
            for r in rows:
                lines.append("| " + r["run"] + " | " + " | ".join(str(r[k][v]) for k, v in headlines.items()) + " |")
            lines.append("| mean | " + " | ".join(str(sum(r[k][v] or 0 for r in rows) / len(rows)) for k, v in headlines.items()) + " |")
            root.mkdir(parents=True, exist_ok=True)
            (root / "corpus.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    elif args.mode == "replay":
        _load_replay()
        replay_run(args.run, args.to, args.choices)


if __name__ == "__main__":
    main()
