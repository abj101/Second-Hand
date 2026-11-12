import json
from types import SimpleNamespace

from player import card, review, run
from player.journal import Journal
from player.review import Reviewer, compress, lessons, objectives
from tests.agent.fakes import StubModel
from tests.player.screens import sensed
from tests.player.test_run import fake


def reply(**data): return SimpleNamespace(data=data, ms=1.0, text="")


def stub_state(tmp_path, region="R1", goal="Leave the house."):
    """What Reviewer and card read from a decision: a map with a fixed region, a journal and no text yet."""
    journal = Journal(tmp_path / "memory" / "journal.jsonl")
    return SimpleNamespace(map=SimpleNamespace(area="A", region=lambda: region, pos=(0, 0)), step=1, texts=[], journal=journal,
                           objectives=[], lessons=[], goal=goal)


def long_journal(journal, n=30):
    for i in range(n):
        k = journal.open(i + 1, f"walk through the tall grass toward gate {i} and read the sign there", "", "view_scrolled")
        journal.close(k, wake="finished", effects=["view_scrolled"], outcome="moved")


def test_objective_without_a_verbatim_game_quote_is_dropped(tmp_path):
    texts = ["Oak says\n   hello there!", "Go north."]
    events = []
    model = StubModel([reply(new=[{"text": "Talk to Oak", "quote": "Oak says hello there!"},
                                  {"text": "Find the key", "quote": "The key is hidden upstairs"}], closed=[])])
    kept = objectives(model, texts, [], (), (), lambda kind, **row: events.append((kind, row)))
    assert [(o["text"], o["quote"], o["status"]) for o in kept] == [("Talk to Oak", "Oak says hello there!", "open")]
    assert [kind for kind, _ in events] == ["dropped"] and events[0][1]["text"] == "Find the key"


def test_objective_closes_only_on_a_later_quote_or_a_measured_fact(tmp_path):
    texts = ["Oak says hello there!", "The lab door is open now."]
    open_at_first = [{"id": "O1", "text": "Talk to Oak", "quote": "Oak says hello there!", "step": 1, "status": "open", "idx": 0}]
    open_at_second = [{"id": "O1", "text": "Enter the lab", "quote": "The lab door is open now.", "step": 2, "status": "open", "idx": 1}]

    def close(current, closed, facts=()):
        model = StubModel([reply(new=[], closed=closed)])
        return objectives(model, texts, [], current, facts)[0]

    assert close(open_at_first, [{"id": "O1", "quote": "Oak says hello there!"}])["status"] == "open"  # the same text it was found in
    assert close(open_at_second, [{"id": "O1", "quote": "Oak says hello there!"}])["status"] == "open"  # an earlier text
    later = close(open_at_first, [{"id": "O1", "quote": "The lab door is open now."}])
    assert later["status"] == "closed" and later["closed_by"] == {"quote": "The lab door is open now."}
    by_fact = close(open_at_first, [{"id": "O1", "fact": "entered lab"}], facts=("entered lab",))
    assert by_fact["status"] == "closed" and by_fact["closed_by"] == {"fact": "entered lab"}
    assert close(open_at_first, [{"id": "O1", "fact": "entered cave"}], facts=("entered lab",))["status"] == "open"


def test_reviewer_triggers_are_fixed_and_at_most_once_per_decision(tmp_path):
    rv = Reviewer(tmp_path, tmp_path / "store.jsonl", "r1")
    s = stub_state(tmp_path)
    s.step = 1; assert rv.trigger(s, False) == "new_region"
    s.step = 2; assert rv.trigger(s, False) is None
    s.step = 3; assert rv.trigger(s, True) == "stalled"
    s.step = 25; assert rv.trigger(s, False) == "every_25"

    quiet = Reviewer(tmp_path, tmp_path / "store.jsonl", "r1")
    s.step = 3; quiet.trigger(s, False)  # registers R1 so the step below is not a new-region review
    model = StubModel([reply(new=[], closed=[], why="every_25", stalled=True)])
    quiet.step(model, s, stalled=False)
    assert model.calls == 0 and len(model._replies) == 1 and not (tmp_path / "review.jsonl").exists()

    s.step = 25; s.map.region = lambda: "R2"  # a new region, a 25th decision and a stall at once
    model = StubModel([reply(new=[], closed=[])])
    rv.step(model, s, stalled=True)
    assert model.calls == 1
    assert [json.loads(l) for l in (tmp_path / "review.jsonl").read_text().splitlines()] == [{"step": 25, "kind": "review", "why": "new_region"}]


def test_card_journal_stays_under_1500_characters_after_compression(tmp_path):
    s = sensed(tmp_path)
    long_journal(s.journal)
    model = StubModel([reply(lesson="Word " * 60)])
    lesson, covered = compress(model, s.journal, 1500)
    assert model.calls == 1 and covered == 24 and 0 < len(lesson) <= 200
    s.lessons = [{"id": "L1.30", "text": lesson, "earlier": False}]
    s.objectives = [{"id": "O1", "text": "Talk to Oak", "quote": "Oak says hello there!", "status": "open"}]
    text = card.card(s, card.options(s))
    section = text[text.index("Last decisions:"):]
    section = section[:min(i for i in (section.find("Last text read"), section.find("Options:")) if i > 0)]
    assert "Last decisions:" in text and len(section) <= 1500 and len(text) <= 1500


def test_full_journal_file_is_never_shortened(tmp_path):
    s = stub_state(tmp_path)
    long_journal(s.journal)
    before = s.journal.path.read_bytes()
    compress(StubModel([reply(lesson="Gates need the sign read first.")]), s.journal, 1500)
    rv = Reviewer(tmp_path, tmp_path / "store.jsonl", "r1")
    rv.trigger(s, False)  # registers R1; the step below is a compression, not a review
    s.step = 3
    rv.step(StubModel([reply(lesson="Gates need the sign read first.")]), s)
    assert s.journal.path.read_bytes() == before


def test_lessons_from_earlier_runs_are_shown_as_guesses_and_go_stale_when_contradicted(tmp_path):
    store = tmp_path / "lessons" / "player.jsonl"
    store.parent.mkdir()
    store.write_text("".join(json.dumps(r) + "\n" for r in (
        {"id": "L1.5", "text": "Walk up to the NPC, then press A.", "run": "r1", "step": 5, "source": "guess"},
        {"id": "L1.9", "text": "Doors open with UP.", "run": "r1", "step": 9, "source": "guess"})), encoding="utf-8")
    rv = Reviewer(tmp_path, store, "r2")
    s = stub_state(tmp_path)
    s.step = 3; rv.trigger(s, False)
    model = StubModel([])  # no reply queued: any model call fails the test
    rv.step(model, s)
    assert model.calls == 0
    assert "(from earlier play; may be wrong) Walk up to the NPC, then press A." in card.card(s, [])

    n = s.journal.open(3, "press A at the sign", "as L1.5 said", "text_box")
    s.journal.close(n, wake="expectation_failed", effects=[], outcome="nothing")
    s.step = 4
    rv.step(model, s); rv.step(model, s)
    assert [r for r in review.rows(store) if r.get("stale")] == [{"id": "L1.5", "stale": True, "run": "r2", "step": 4}]
    assert "Walk up" not in card.card(s, []) and [l["id"] for l in s.lessons] == ["L1.9"]
    assert lessons(store) == ["Doors open with UP."]
    assert [l["id"] for l in Reviewer(tmp_path, store, "r3").shown] == ["L1.9"]


def test_notebook_quests_list_objectives_for_the_viewer(tmp_path, monkeypatch):
    rv = Reviewer(tmp_path, tmp_path / "store.jsonl", "r1")
    s = stub_state(tmp_path)
    s.texts = ["Oak says hello there!"]
    s.step = 25
    rv.step(StubModel([reply(new=[{"text": "Talk to Oak", "quote": "Oak says hello there!"}], closed=[])]), s, stalled=True)
    assert rv.quests() == [{"id": "O1", "text": "Talk to Oak", "status": "open", "quote": "Oak says hello there!"}]

    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path / "runs"))
    monkeypatch.setattr(review, "objectives", lambda model, texts, journal, current=(), facts=(), log=None:
                        [{"id": "O1", "text": "Leave the house", "quote": "Mom says leave", "step": 1, "status": "open", "idx": 0}])
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"])] + [reply(do=1, note="go", expect="view_scrolled")] * 40)  # spare replies: the fake world also takes model calls
    model.step = 0
    run.play(env, model, tmp_path / "v2_quests", goal="Leave the house.", decisions=25)  # the 25th decision is a fixed review trigger
    notebook = json.loads((tmp_path / "v2_quests" / "memory" / "notebook.json").read_text(encoding="utf-8"))
    assert notebook["quests"] == [{"id": "O1", "text": "Leave the house", "status": "open", "quote": "Mom says leave"}]
