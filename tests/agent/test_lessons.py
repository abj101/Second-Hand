import json
from pathlib import Path
import pytest

from agent.lessons import Lessons, backup
from scripts import distill as d


def test_load_uses_last_row_per_id_and_render_caps(tmp_path):
    path = tmp_path / "lessons.jsonl"
    path.write_text("\n".join(json.dumps({"id": "l1", "text": text, "when": "world", "status": "active", "confirms": n, "lineages": ["a"]}) for text, n in (("old", 1), ("x" * 500, 2))) + "\n" + json.dumps({"id": "l2", "text": "candidate", "status": "candidate"}), encoding="utf-8")
    store = Lessons(path)
    assert store.rows["l1"]["text"] == "x" * 500
    assert len(store.render(chars=30)) <= 30
    assert "candidate" not in store.render()


def test_distill_digest_never_opens_truth(tmp_path, monkeypatch):
    run = tmp_path / "episode"; run.mkdir()
    (run / "trace.jsonl").write_text('{"step":1,"invocation":1,"place":"p_place_3","next_place":"p_place_4"}\n', encoding="utf-8")
    (run / "memory").mkdir()
    (run / "memory" / "notebook.history").write_text('{"step":1,"op":"text","value":{"text":"The door opens"}}\n', encoding="utf-8")
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path.name == "truth.jsonl": raise AssertionError("truth opened")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    assert "door opens" in d.digest(run, 1)


def test_l4_rejects_bad_eid_quote_reused_cite_and_scrubbed_ids():
    digest = [{"eid": "e1", "step": 1, "text": "the door opens after the bell"}]
    good = {"op": "add", "text": "Wait after the bell", "when": "indoors", "cites": ["e1"], "why": {"e1": "door opens after the bell"}}
    assert d.validate(good, digest, {})
    assert not d.validate({**good, "cites": ["e9"]}, digest, {})
    assert not d.validate({**good, "why": {"e1": "opens"}}, digest, {})
    assert not d.validate({**good, "why": {"e1": "[heard] evidence row"}}, digest, {})
    assert not d.validate({**good, "text": "Wait at place:5"}, digest, {})
    prior = {"status": "candidate", "cites": [{"eid": "e1", "lineage": "a", "step": 1, "evidence": digest[0]["text"]}]}
    assert not d.validate({**good, "op": "confirm", "id": "l1"}, digest, prior, "a")


def test_lineage_independence_and_status_arithmetic():
    from scripts.distill import independent
    assert not independent([{"lineage": "same", "steps": [4, 5]}], "same", [5, 6])
    assert independent([{"lineage": "same", "steps": [4, 5]}], "same", [6])
    assert independent([{"lineage": "same", "steps": [4]}], "other", [4])
    store = Lessons("missing.jsonl")
    store.rows["l1"] = {"id": "l1", "status": "active", "cites": [], "lineages": [], "helped": 0, "hurt": 0, "confirms": 0, "contradicts": 0}
    from scripts.distill import update
    update(store, [], [], "x", {}, {"l1": (0, 1)})
    assert store.rows["l1"]["hurt"] == 1 and store.rows["l1"]["status"] == "retired"


def test_backup_copies_store_before_overwrite(tmp_path):
    path = tmp_path / "lessons.jsonl"; path.write_text("original", encoding="utf-8")
    backup(path)
    assert path.with_suffix(".jsonl.bak").read_text(encoding="utf-8") == "original"


def test_distill_wraps_ledger_and_uses_separate_calls_log(tmp_path, monkeypatch):
    run = tmp_path / "episode"; run.mkdir()
    (run / "manifest.jsonl").write_text('{"invocation":1,"t":"lineage"}\n', encoding="utf-8")
    (run / "trace.jsonl").write_text('{"step":1,"invocation":1}\n', encoding="utf-8")
    (run / "memory").mkdir(); (run / "memory" / "notebook.history").write_text("", encoding="utf-8")
    calls = []; monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("scripts.run_agent._ledger", lambda *args: calls.append(args))
    class Fake:
        _post = lambda self, payload: None
        def ask(self, *args, **kwargs):
            self._post({})
            return type("R", (), {"data": {"ops": []}})()
    d.distill(run, model=Fake(), store=tmp_path / "lessons.jsonl")
    assert calls and calls[0][1:] == ("distill", 2)
    assert (tmp_path / "lessons.jsonl.responses.jsonl").exists()
    assert (tmp_path / "lessons.calls.jsonl").exists()


def test_lessons_sources_contain_no_truth_or_ram_access():
    root = Path(__file__).resolve().parents[2]
    for path in (root / "agent/lessons.py", root / "scripts/distill.py"):
        source = path.read_text(encoding="utf-8").lower()
        assert "truth.jsonl" not in source and ".ram(" not in source


def test_quote_bearing_fake_response_is_validated_and_stored(tmp_path, monkeypatch):
    run = tmp_path / "episode"; run.mkdir()
    (run / "manifest.jsonl").write_text('{"invocation":1,"t":"lineage","game":"fixture"}\n', encoding="utf-8")
    (run / "trace.jsonl").write_text('{"step":1,"invocation":1}\n', encoding="utf-8")
    (run / "memory").mkdir()
    (run / "memory" / "notebook.history").write_text('{"step":1,"op":"text","value":{"text":"The door opens after the bell"}}\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path); monkeypatch.setattr("scripts.run_agent._ledger", lambda *args: None)
    class Fake:
        _post = lambda self, payload: None
        def ask(self, system, user, **kwargs):
            self.schema, self.prompt = kwargs["schema"], user
            self._post({})
            return type("Reply", (), {"data": {"ops": [{"op": "add", "text": "Wait for the signal", "when": "indoors", "cites": ["e1"], "why": {"e1": "door opens after the bell"}}]}})()
    fake = Fake(); store = tmp_path / "scratch" / "fixture.jsonl"
    kept = d.distill(run, model=fake, store=store)
    assert len(kept) == 1 and len(Lessons(store).rows) == 1
    assert "8 consecutive characters" in fake.prompt and fake.schema["properties"]["ops"]["maxItems"] == 5
    assert (store.parent / "fixture.calls.jsonl").exists()
    assert not (run / "calls.jsonl").exists()
    d.distill(run, model=Fake())
    assert (tmp_path / "runs/lessons/fixture.jsonl").exists()
    assert (tmp_path / "runs/lessons/fixture.calls.jsonl").exists()


def test_old_manifest_requires_explicit_game_for_default_store(tmp_path, monkeypatch):
    run = tmp_path / "old_run"; run.mkdir()
    (run / "manifest.jsonl").write_text('{"invocation":1}\n', encoding="utf-8")
    (run / "trace.jsonl").write_text("", encoding="utf-8")
    (run / "memory").mkdir(); (run / "memory" / "notebook.history").write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="--game is required"):
        d.distill(run)
    monkeypatch.chdir(tmp_path); monkeypatch.setattr("scripts.run_agent._ledger", lambda *args: None)
    class Fake:
        _post = lambda self, payload: None
        def ask(self, *args, **kwargs):
            self._post({})
            return type("Reply", (), {"data": {"ops": []}})()
    d.distill(run, game="fixture", model=Fake())
    assert (tmp_path / "runs/lessons/fixture.jsonl").exists()


def test_observe_closures_are_distilled_and_counted_once_by_status(tmp_path, monkeypatch):
    run = tmp_path / "episode"; run.mkdir()
    (run / "manifest.jsonl").write_text('{"invocation":1,"t":"lineage"}\n', encoding="utf-8")
    (run / "trace.jsonl").write_text('{"step":5,"invocation":1}\n', encoding="utf-8")
    (run / "memory").mkdir()
    done = {"step": 5, "op": "observe", "quest": {"key": "q1", "status": "done", "closed": 5, "text": "Visit the north hall", "reason": "reached", "lessons": ["l1"]}}
    dropped = {"step": 5, "op": "observe", "quest": {"key": "q2", "status": "dropped", "closed": 5, "text": "Try the old route", "reason": "blocked", "lessons": ["l1"]}}
    (run / "memory" / "notebook.history").write_text("".join(json.dumps(event) + "\n" for event in (done, done, dropped)), encoding="utf-8")
    evidence = d.digest(run, 1)
    assert evidence.count("[quest close]") == 2
    monkeypatch.chdir(tmp_path); monkeypatch.setattr("scripts.run_agent._ledger", lambda *args: None)
    store = tmp_path / "lessons.jsonl"
    store.write_text(json.dumps({"id": "l1", "text": "Wait", "when": "indoors", "status": "active", "cites": [], "lineages": ["old"], "ranges": [], "helped": 0, "hurt": 0, "confirms": 2, "contradicts": 0, "version": 1}) + "\n", encoding="utf-8")
    class Fake:
        _post = lambda self, payload: None
        def ask(self, *args, **kwargs):
            self._post({})
            return type("Reply", (), {"data": {"ops": []}})()
    d.distill(run, model=Fake(), store=store)
    lesson = Lessons(store).rows["l1"]
    assert lesson["helped"] == 1 and lesson["hurt"] == 1 and lesson["version"] == 2


def test_validation_rejects_malformed_cites_and_reused_evidence_after_renumbering():
    evidence = [{"eid": "e2", "step": 4, "text": "heard: door opens after bell"}]
    op = {"op": "confirm", "id": "l1", "cites": ["e2"], "why": {"e2": "door opens after bell"}}
    prior = {"status": "candidate", "cites": [{"lineage": "same", "step": 4, "eid": "e1", "evidence": "heard: door opens after bell"}]}
    assert not d.validate({**op, "cites": [["e2"]]}, evidence, prior, "same")
    assert not d.validate({**op, "cites": [1]}, evidence, prior, "same")
    assert not d.validate(op, evidence, prior, "same")
    assert d.validate(op, evidence, prior, "other")


def test_candidate_promotes_only_on_nonoverlapping_full_range_and_versions_change():
    store = Lessons("unused.jsonl")
    row = {"eid": "e1", "step": 2, "text": "heard: door opens after bell"}
    add = {"op": "add", "text": "Wait for a signal", "when": "indoors", "cites": ["e1"], "why": {"e1": "door opens after bell"}}
    d.update(store, [add], [row], "lineage", {"e1": 2}, range_steps=[1, 2, 3])
    lesson = next(iter(store.rows.values()))
    confirm = {"op": "confirm", "id": lesson["id"], "cites": ["e1"], "why": {"e1": "door opens after bell"}}
    d.update(store, [confirm], [row], "lineage", {"e1": 2}, range_steps=[3, 4])
    assert lesson["status"] == "candidate" and lesson["confirms"] == 0
    second = {"eid": "e2", "step": 8, "text": "heard: bell rings before the door opens"}
    confirm2 = {"op": "confirm", "id": lesson["id"], "cites": ["e2"], "why": {"e2": "bell rings before the door opens"}}
    d.update(store, [confirm2], [second], "lineage", {"e2": 8}, range_steps=[7, 8])
    assert lesson["status"] == "active" and lesson["confirms"] == 1 and lesson["version"] == 2


def test_contradiction_only_retires_and_helped_hurt_update_arithmetic_and_version():
    store = Lessons("unused.jsonl")
    row = {"id": "l1", "text": "Wait", "when": "indoors", "status": "candidate", "cites": [], "lineages": ["a"], "ranges": [{"lineage": "a", "steps": [1]}], "helped": 0, "hurt": 0, "confirms": 0, "contradicts": 0, "version": 1}
    store.rows["l1"] = row
    evidence = [{"eid": "e1", "step": 7, "text": "heard: waiting made no difference"}]
    conflict = {"op": "contradict", "id": "l1", "cites": ["e1"], "why": {"e1": "waiting made no difference"}}
    d.update(store, [conflict], evidence, "b", {"e1": 7}, range_steps=[7])
    assert row["status"] == "retired" and row["contradicts"] == 1 and row["version"] == 2
    d.update(store, [], [], "c", {}, {"l1": (1, 0)})
    assert row["helped"] == 1 and row["version"] == 3 and row["status"] == "retired"
    d.update(store, [], [], "d", {}, {"l1": (0, 1)})
    assert row["hurt"] == 1 and row["version"] == 4 and row["status"] == "retired"
    assert not d.validate({"op": "confirm", "id": "l1", "cites": ["e2"], "why": {"e2": "another valid quote"}}, [{"eid": "e2", "step": 9, "text": "heard: another valid quote"}], row, "e")


def test_digest_uses_latest_in_range_checkpoint_and_place_labels_as_single_rows(tmp_path):
    run = tmp_path / "episode"; (run / "memory").mkdir(parents=True)
    (run / "trace.jsonl").write_text(''.join(json.dumps({"step": s, "invocation": 2, "next_place": pid}) + "\n" for s, pid in ((4, "p_place_2"), (5, "p_place_3"))), encoding="utf-8")
    (run / "memory" / "places.jsonl").write_text('\n'.join(json.dumps({"id": pid, "name": label}) for pid, label in (("p_place_2", "North Hall"), ("p_place_3", "Quiet Room"))) + "\n", encoding="utf-8")
    (run / "memory" / "notebook.history").write_text('{"step":4,"op":"text","value":{"text":"First line\\nsecond line"}}\n{"step":5,"op":"text","value":{"text":"Newest heard line"}}\n', encoding="utf-8")
    for step, fails in ((4, {"old": 1}), (5, {"new": 2})):
        path = run / "checkpoint" / str(step); path.mkdir(parents=True)
        (path / "harness.json").write_text(json.dumps({"planner": {"fails": fails}}), encoding="utf-8")
    text = d.digest(run, 2); records = d.digest_rows(text)
    assert "new: 2" in text and "old: 1" not in text
    assert "North Hall" in text and "Quiet Room" in text and "p_place_" not in text
    heard = [row for row in records if "First line second line" in row["text"]]
    assert len(heard) == 1
    assert text.index("Newest heard line") < text.index("First line second line")


def test_render_budget_counts_newlines_and_documents_dropped_lesson(tmp_path):
    store = Lessons(tmp_path / "none.jsonl")
    store.rows = {f"l{i}": {"id": f"l{i}", "text": "x" * 8, "when": "y", "status": "active", "confirms": 1, "lineages": ["a"]} for i in (1, 2)}
    rendered = store.render(chars=44)
    assert len(rendered) <= 44
    assert rendered.count("\n") <= 1
    assert "drop those past the character limit" in Lessons.render.__doc__


def test_digest_sorts_structured_planner_failures_and_keeps_why_action(tmp_path):
    run = tmp_path / "episode"; run.mkdir()
    (run / "trace.jsonl").write_text("".join(json.dumps({"step": step, "invocation": invocation}) + "\n" for step, invocation in ((100, 2), (101, 2), (102, 3))), encoding="utf-8")
    for step, fails in (
        (100, {"older": {"n": 100, "why": "stale row", "act": "old action"}}),
        (101, {"p_place_42": {"n": 8, "why": "verdict no_change", "act": "buttons A", "avoid": [3, -4], "blocker": "p_place_99"}, "route": {"n": 1, "why": "route blocked", "act": "no response"}}),
        (102, {"outside": {"n": 99, "why": "outside invocation"}}),
    ):
        path = run / "checkpoint" / str(step); path.mkdir(parents=True)
        (path / "harness.json").write_text(json.dumps({"planner": {"fails": fails}}), encoding="utf-8")
    text = d.digest(run, 2)
    assert "n=8" in text and "verdict no_change" in text and "buttons A" in text
    assert "n=1" in text and "route blocked" in text
    assert text.index("n=8") < text.index("n=1")
    assert "stale row" not in text and "outside invocation" not in text
    assert "p_place_42" not in text and "p_place_99" not in text and "3,-4" not in text


def test_distill_prompt_and_schema_define_each_evidence_operation(tmp_path, monkeypatch):
    run = tmp_path / "episode"; run.mkdir()
    (run / "manifest.jsonl").write_text('{"invocation":1,"t":"lineage"}\n', encoding="utf-8")
    (run / "trace.jsonl").write_text('{"step":1,"invocation":1}\n', encoding="utf-8")
    (run / "memory").mkdir()
    (run / "memory" / "notebook.history").write_text('{"step":1,"op":"text","value":{"text":"The sign says wait for the bell"}}\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path); monkeypatch.setattr("scripts.run_agent._ledger", lambda *args: None)
    class Fake:
        def __init__(self): self.requested_schema = self.prompt = None; self.posts = 0
        def _post(self, payload): self.posts += 1; return None
        def ask(self, system, user, *, schema):
            self.requested_schema, self.prompt = schema, user
            self._post({})
            # Deliberately malformed like the failed gate shape; it must not be coerced into an add.
            return type("Reply", (), {"data": {"ops": [{"cite": "e1", "why": "the sign says wait"}]}})()
    fake = Fake(); store = tmp_path / "lessons.jsonl"
    assert d.distill(run, model=fake, store=store) == []
    assert Lessons(store).rows == {} and fake.posts == 1
    for phrase in ("Learn only from this agent's own play record", "game text actually says", "Review all available evidence categories: quest outcomes, failure patterns and their counts, and direct instructions in game text", "distinct actionable lessons across categories", "do not stop after the easiest single quote", "use fewer or none if the evidence supports fewer", "never pad, duplicate, or fabricate a lesson", "confirm", "contradict", "Return at most 5", "8 consecutive characters copied exactly", "free of place, thing, frontier, quest, or text IDs, coordinates, and step numbers", "replace every REPLACE placeholder"):
        assert phrase in fake.prompt
    variants = fake.requested_schema["properties"]["ops"]["items"]["oneOf"]
    required = {variant["properties"]["op"]["enum"][0]: set(variant["required"]) for variant in variants}
    assert required == {"add": {"op", "text", "when", "cites", "why"}, "confirm": {"op", "id", "cites", "why"}, "contradict": {"op", "id", "cites", "why"}}
    assert fake.requested_schema["properties"]["ops"]["maxItems"] == 5
