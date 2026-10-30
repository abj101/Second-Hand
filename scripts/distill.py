"""Offline distillation of one invocation's agent-visible records."""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent.lessons import ID_RE, Lessons, backup
from agent.model import Ollama


def rows(path):
    if not path.exists(): return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _safe(value):
    return ID_RE.sub("<id>", " ".join(str(value).split()))


def _closed_quest(event, steps):
    if not isinstance(event, dict) or event.get("op") not in ("done", "drop", "observe"): return None
    quest = event.get("quest")
    if not isinstance(quest, dict) or quest.get("status") not in ("done", "dropped"): return None
    step = quest.get("closed", event.get("step"))
    return (quest, step) if type(step) is int and step in steps else None


def _digest_records(run, invocation):
    run = Path(run)
    trace = [r for r in rows(run / "trace.jsonl") if r.get("invocation") == invocation]
    steps = {r.get("step") for r in trace}
    evidence = []
    def add(kind, text, step=0):
        content = _safe(text)
        eid = f"e{len(evidence)+1}"
        record = {"eid": eid, "kind": kind, "step": step, "text": content}
        size = sum(len(r["eid"]) + len(r["kind"]) + len(r["text"]) + 5 for r in evidence) + len(eid) + len(kind) + len(content) + 5
        if content and size <= 9000: evidence.append(record)
    history = rows(run / "memory" / "notebook.history")
    seen_closures = set()
    for event in history:
        closure = _closed_quest(event, steps)
        if closure:
            quest, closed = closure; identity = (closed, quest.get("key") or event.get("key") or quest.get("text"), quest.get("status"))
            if identity not in seen_closures:
                seen_closures.add(identity)
                add("quest close", " ".join(str(quest.get(k, "")) for k in ("text", "reason", "why")), closed)
    checkpoints = sorted((run / "checkpoint").glob("*/harness.json"), key=lambda p: int(p.parent.name) if p.parent.name.isdigit() else -1)
    in_range = [p for p in checkpoints if p.parent.name.isdigit() and int(p.parent.name) in steps]
    if in_range:
        path = in_range[-1]
        planner = json.loads(path.read_text(encoding="utf-8")).get("planner", {})
        def fail_count(item):
            value = item[1].get("n", 0) if isinstance(item[1], dict) else item[1]
            return value if type(value) in (int, float) else 0
        for fail, detail in sorted((planner.get("fails") or {}).items(), key=lambda item: (-fail_count(item), str(item[0]))):
            if isinstance(detail, dict):
                text = f"n={fail_count((fail, detail))}; " + "; ".join(f"{label}: {detail[key]}" for key, label in (("why", "why"), ("act", "action")) if isinstance(detail.get(key), str) and detail[key])
            else: text = f"{fail}: {detail}"
            add("planner fail", text, int(path.parent.name))
    place_labels = {}
    for place in rows(run / "memory" / "places.jsonl"):
        label = place.get("name") or next(iter(place.get("aliases", [])), None)
        if isinstance(label, str) and label: place_labels[place.get("id")] = label
    seen = set()
    for row in trace:
        place_id = row.get("next_place")
        label = row.get("next_place_label") or row.get("place_label") or place_labels.get(place_id)
        identity = place_id or label
        if isinstance(label, str) and label and identity not in seen:
            seen.add(identity); add("first visit", label, row.get("step", 0))
    for event in reversed(history):
        if event.get("step") in steps and event.get("op") in ("text", "log"):
            value = event.get("value", {})
            add("heard", value.get("text", event.get("text", "")), event.get("step", 0))
    return evidence


def digest(run, invocation):
    """Return numbered, one-line evidence rows; no evaluator truth is read."""
    return "\n".join(f'{r["eid"]} [{r["kind"]}] {r["text"]}' for r in _digest_records(run, invocation))


def digest_rows(value):
    found = []
    for line in value.splitlines():
        match = re.match(r"^(e\d+) \[([^]]+)\] (.*)$", line)
        if match: found.append({"eid": match[1], "kind": match[2], "text": match[3]})
    return found


def validate(op, evidence_rows, prior, lineage=None):
    if not isinstance(op, dict) or op.get("op") not in ("add", "confirm", "contradict"): return False
    cites = op.get("cites")
    if not isinstance(cites, list) or not cites or any(not isinstance(c, str) for c in cites) or len(set(cites)) != len(cites): return False
    by_id = {row["eid"]: row for row in evidence_rows if isinstance(row, dict) and isinstance(row.get("eid"), str) and isinstance(row.get("text"), str)}
    if op["op"] == "add":
        if not isinstance(op.get("text"), str) or not op["text"] or not isinstance(op.get("when"), str) or not op["when"]: return False
    elif not isinstance(op.get("id"), str) or not prior or prior.get("status") == "retired": return False
    used = set()
    for cite in prior.get("cites", []):
        if isinstance(cite, dict) and isinstance(cite.get("lineage"), str) and type(cite.get("step")) is int and isinstance(cite.get("evidence"), str):
            used.add((cite["lineage"], cite["step"], cite["evidence"]))
    op_evidence = set()
    quotes = op.get("why")
    if not isinstance(quotes, dict): return False
    for cite in cites:
        row = by_id.get(cite); quote = quotes.get(cite)
        if row is None or not isinstance(quote, str) or len(quote) < 8 or quote not in row["text"]: return False
        step = row.get("step")
        evidence = (lineage, step, row["text"])
        if evidence in used or evidence in op_evidence: return False
        op_evidence.add(evidence)
    return not ID_RE.search(str(op.get("text", "")) + " " + str(op.get("when", "")))


def independent(prior_ranges, lineage, steps):
    return any(old.get("lineage") != lineage or not set(old.get("steps", [])) & set(steps) for old in prior_ranges)


def update(lessons, ops, evidence_rows, lineage, steps, usage=None, range_steps=()):
    kept = []
    range_steps = sorted({s for s in range_steps if type(s) is int})
    for op in ops[:5] if isinstance(ops, list) else []:
        ident = op.get("id") if isinstance(op, dict) and isinstance(op.get("id"), str) else None
        prior = lessons.rows.get(ident, {})
        if not validate(op, evidence_rows, prior, lineage): continue
        evidence = {r["eid"]: r for r in evidence_rows}
        cites = [{"lineage": lineage, "step": evidence[eid].get("step", steps.get(eid, 0)), "eid": eid,
                  "evidence": evidence[eid]["text"], "why": op["why"][eid]} for eid in op["cites"]]
        if op["op"] == "add":
            ident = f'l{max([int(re.sub(r"\D", "", x) or 0) for x in lessons.rows] + [0]) + 1}'
            # Full invocation ranges preserve independence evidence beyond the rows explicitly cited.
            lessons.rows[ident] = {"id": ident, "text": op["text"], "when": op["when"], "cites": cites, "lineages": [lineage], "ranges": [{"lineage": lineage, "steps": sorted(set(range_steps))}], "helped": 0, "hurt": 0, "confirms": 0, "contradicts": 0, "status": "candidate", "version": 1}
        else:
            prior_ranges = list(prior.get("ranges", [])) or [{"lineage": c.get("lineage"), "steps": [c.get("step")] } for c in prior.get("cites", [])]
            promotes = op["op"] == "confirm" and independent(prior_ranges, lineage, range_steps)
            prior["cites"].extend(cites); prior["lineages"] = sorted(set(prior.get("lineages", []) + [lineage]))
            prior.setdefault("ranges", []).append({"lineage": lineage, "steps": sorted(set(range_steps))})
            prior["confirms" if op["op"] == "confirm" else "contradicts"] += 1
            if promotes: prior["status"] = "active"
            prior["version"] = prior.get("version", 1) + 1
            lessons.rows[ident] = prior
        kept.append(op)
    for ident, (helped, hurt) in (usage or {}).items():
        if ident in lessons.rows:
            row = lessons.rows[ident]; row["helped"] += helped; row["hurt"] += hurt
            if helped or hurt:
                row["version"] = row.get("version", 1) + 1
                if row["contradicts"] + row["hurt"] > row["confirms"] + row["helped"]: row["status"] = "retired"
    for row in lessons.rows.values():
        if row.get("contradicts", 0) + row.get("hurt", 0) > row.get("confirms", 0) + row.get("helped", 0): row["status"] = "retired"
    return kept


def distill(run, invocation=None, store=None, max_calls=2, model=None, game=None):
    run = Path(run); manifest = rows(run / "manifest.jsonl")
    invocation = invocation if invocation is not None else manifest[-1]["invocation"]
    trace = [r for r in rows(run / "trace.jsonl") if r.get("invocation") == invocation]
    first = next((r for r in manifest if r.get("invocation") == 1), {})
    lineage = first.get("lineage") or first.get("t") or run.name
    evidence_rows = _digest_records(run, invocation)
    evidence_text = "\n".join(f'{r["eid"]} [{r["kind"]}] {r["text"]}' for r in evidence_rows)
    steps = {r["eid"]: r.get("step", 0) for r in evidence_rows}
    game = game or manifest[-1].get("game") if manifest else game
    if store is None and not game: raise ValueError("--game is required when the run manifest has no game field")
    store = Path(store) if store else Path("runs/lessons") / f"{game}.jsonl"
    lessons = Lessons(store); usage = {}
    trace_steps = {r.get("step") for r in trace}
    seen_closures = set()
    for event in rows(run / "memory" / "notebook.history"):
        closure = _closed_quest(event, trace_steps)
        if not closure: continue
        quest, closed = closure; identity = (closed, quest.get("key") or event.get("key") or quest.get("text"), quest.get("status"))
        if identity in seen_closures: continue
        seen_closures.add(identity)
        ids = quest.get("lessons", [])
        for ident in [ids] if isinstance(ids, str) else ids if isinstance(ids, list) else []:
            if isinstance(ident, str): usage.setdefault(ident, [0, 0])[0 if quest["status"] == "done" else 1] += 1
    calls = store.parent / f"{store.stem}.calls.jsonl"; calls.parent.mkdir(parents=True, exist_ok=True); calls.touch(exist_ok=True)
    def log(row):
        with calls.open("a", encoding="utf-8") as f: f.write(json.dumps(row) + "\n")
    model = model or Ollama("gemma4:31b-cloud", cache_dir=Path(".cache/model"), log=log)
    post, count = model._post, [0]
    from scripts.run_agent import _ledger
    def guarded(payload):
        if count[0] >= max_calls: raise RuntimeError("distill call cap")
        _ledger(run, "distill", max_calls); count[0] += 1
        return post(payload)
    model._post = guarded
    prompt = (
        "Learn only from this agent's own play record. Prefer what the game text actually says over your interpretation or conjecture. "
        "Return at most 5 operations in this JSON format; replace every REPLACE placeholder, cite only evidence rows listed below, and return no unsupported claim. "
        "Review all available evidence categories: quest outcomes, failure patterns and their counts, and direct instructions in game text. "
        "Look for distinct actionable lessons across categories; do not stop after the easiest single quote. Return up to 5 distinct supported lessons or operations, use fewer or none if the evidence supports fewer, and never pad, duplicate, or fabricate a lesson. "
        "The example e12 and l1 are placeholders; use only e-numbers and lesson IDs that actually appear below.\n"
        '{"ops":[{"op":"add","text":"REPLACE_WITH_A_REUSABLE_RULE","when":"REPLACE_WITH_THE_SITUATION","cites":["e12"],"why":{"e12":"REPLACE_WITH_8_OR_MORE_CONSECUTIVE_VERBATIM_CHARACTERS_FROM_E12"}}]}\n'
        'To update an existing lesson, use {"op":"confirm","id":"l1","cites":["e12"],"why":{"e12":"REPLACE_WITH_8_OR_MORE_CONSECUTIVE_VERBATIM_CHARACTERS_FROM_E12"}} or '
        '{"op":"contradict","id":"l1","cites":["e12"],"why":{"e12":"REPLACE_WITH_8_OR_MORE_CONSECUTIVE_VERBATIM_CHARACTERS_FROM_E12"}}. '
        "Use add for a new reusable rule, confirm when new evidence supports the existing lesson, and contradict when new evidence argues against it. "
        "For each cited e-number, why must be a quote of at least 8 consecutive characters copied exactly from that evidence row's content. "
        "Only cite evidence that supports the lesson; do not cite invented facts. Keep text and when free of place, thing, frontier, quest, or text IDs, coordinates, and step numbers. "
        "Treat the record as imperfect: say what the evidence supports, and do not turn a guess into a fact.\n"
        "Evidence rows:\n" + evidence_text + "\nExisting lessons:\n" + json.dumps(list(lessons.rows.values()) )
    )
    text_schema = {"type": "string"}
    cites_schema = {"type": "array", "minItems": 1, "uniqueItems": True, "items": {"type": "string", "pattern": "^e\\d+$"}}
    why_schema = {"type": "object", "minProperties": 1, "additionalProperties": {"type": "string"}}
    schema = {"type": "object", "properties": {"ops": {"type": "array", "maxItems": 5, "items": {"oneOf": [
        {"type": "object", "properties": {"op": {"type": "string", "enum": ["add"]}, "text": text_schema, "when": text_schema, "cites": cites_schema, "why": why_schema}, "required": ["op", "text", "when", "cites", "why"], "additionalProperties": False},
        {"type": "object", "properties": {"op": {"type": "string", "enum": ["confirm"]}, "id": {"type": "string"}, "cites": cites_schema, "why": why_schema}, "required": ["op", "id", "cites", "why"], "additionalProperties": False},
        {"type": "object", "properties": {"op": {"type": "string", "enum": ["contradict"]}, "id": {"type": "string"}, "cites": cites_schema, "why": why_schema}, "required": ["op", "id", "cites", "why"], "additionalProperties": False},
    ]}}}, "required": ["ops"], "additionalProperties": False}
    answer = model.ask("Follow the explicit operation instructions and schema. Return only the JSON object; every why value must be an exact quote of at least 8 characters from its cited row.", prompt, schema=schema)
    ops = answer.data.get("ops", []) if answer.data and isinstance(answer.data.get("ops", []), list) else []
    raw_path = store.with_suffix(store.suffix + ".responses.jsonl"); raw_path.parent.mkdir(parents=True, exist_ok=True)
    with raw_path.open("a", encoding="utf-8") as f: f.write(json.dumps(answer.data or {}) + "\n")
    before = set(lessons.rows); backup(store)
    kept = update(lessons, ops, evidence_rows, lineage, steps, usage, trace_steps)
    changed = [r for ident, r in lessons.rows.items() if ident not in before or ident in {op.get("id") for op in kept if isinstance(op, dict)} or ident in usage]
    with store.open("a", encoding="utf-8") as f:
        for row in changed: f.write(json.dumps(row) + "\n")
    with store.with_suffix(".log.md").open("a", encoding="utf-8") as f:
        for row in changed: f.write(f'- {row["id"]} ({row["status"]}): {row["text"]} — {row["when"]}\n')
    return kept


def main():
    p = argparse.ArgumentParser(); p.add_argument("run", type=Path); p.add_argument("--invocation", type=int); p.add_argument("--store", type=Path); p.add_argument("--game"); p.add_argument("--max-calls", type=int, default=2)
    a = p.parse_args(); distill(a.run, a.invocation, a.store, a.max_calls, game=a.game)


if __name__ == "__main__": main()
