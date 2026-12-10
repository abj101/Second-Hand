import json
from types import SimpleNamespace

from player import card, run
from player.know import resolve
from player.records import Records
from player.review import Reviewer, propose
from tests.agent.fakes import StubModel
from tests.player.screens import sensed
from tests.player.test_run import fake


def reply(**data): return SimpleNamespace(data=data, ms=1.0, text="")


def lead(q, target="", sort="instruction"): return {"quote": q, "target": target, "sort": sort}


def state(tmp_path, texts=()):
    s = sensed(tmp_path); s.map.region = lambda *a: None
    s.texts = list(texts)
    return s


def feed(rv, s, texts, *leads):
    """One decision in which `texts` were read and the reviewer proposed `leads`."""
    s.step += 1; s.texts += texts
    rv.step(StubModel([reply(new=list(leads))]), s)


def test_a_lead_without_a_verbatim_quote_or_with_a_target_not_in_it_is_dropped():
    texts = ["Oak says\n   hello there!", "Go north."]
    events = []
    model = StubModel([reply(new=[lead("Oak says hello there!", "Oak"), lead("The key is hidden upstairs", "key"), lead("Oak says hello there!", "Gary"), lead("??? ???? ???? ???? ??? ?", "")])])
    kept = propose(model, texts, texts, [], [], lambda kind, **row: events.append(kind))
    assert [(k["quote"], k["target"], k["sort"]) for k in kept] == [("Oak says hello there!", "Oak", "instruction")] and events.count("dropped") == 3


def test_three_leads_then_a_new_instruction_replaces_the_stalest_and_a_reached_one_first(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    rv.records = Records(tmp_path / "memory", s.looks)
    for t in ("PALLET", "VIRIDIAN", "PEWTER", "CERULEAN", "VERMILION"): rv.records.name(rv.records.new("place", 0), t, "sign")  # a lead is shown once a record names its target
    for t in ("PALLET", "VIRIDIAN", "PEWTER"): feed(rv, s, [f"Go to {t} now."], lead(f"Go to {t} now.", t))
    rv.leads[0]["used"] = 50  # L1 was used: L2 is the stalest
    feed(rv, s, ["Go to CERULEAN now."], lead("Go to CERULEAN now.", "CERULEAN"))
    assert [l["id"] for l in s.objectives] == ["L1", "L3", "L4"] and rv.leads[1]["status"] == "stale" and rv.leads[1]["evidence"]["replaced_by"] == "L4"
    rv.leads[2]["status"] = "reached"  # a reached lead goes before the stalest
    feed(rv, s, ["Go to VERMILION now."], lead("Go to VERMILION now.", "VERMILION"))
    assert [l["id"] for l in s.objectives] == ["L1", "L4", "L5"] and rv.leads[2]["status"] == "stale"


def test_information_and_flavour_are_kept_in_the_file_but_never_live(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    feed(rv, s, ["The lab is big and old.", "Hello there friend!"], lead("The lab is big and old.", "", "information"), lead("Hello there friend!", "", "flavour"))
    assert s.objectives == [] and [l["sort"] for l in json.loads((tmp_path / "memory" / "leads.json").read_text())] == ["information", "flavour"]
    assert card.card(s, card.options(s)).count("Lead L") == 0


def test_a_lead_resolves_through_a_record_never_by_words_shared_with_texts(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    rv.records = s.records = Records(tmp_path / "memory", s.looks)
    s.texts = [f"THE POKEMON {i} talk" for i in range(12)]
    s.text_places = [("OAK door", s.map.area, (6, 5), "UP")]  # a text that shares the target's word is not a place
    feed(rv, s, ["Take THE POKEMON to Oak."], lead("Take THE POKEMON to Oak.", "Oak"))
    assert resolve(rv.leads[0], s)[0] is None  # the lead made a name-only record
    oak = rv.records.by_name("Oak"); assert resolve(rv.leads[0], s) == (None, [oak])  # named but not seen yet
    oak.where[f"{s.map.area}|6|5"] = 2
    dest, _ = resolve(rv.leads[0], s)
    assert dest.pos == (6, 5) and dest.area == s.map.area and dest.kind == "thing"


def test_arriving_next_to_the_target_record_sets_reached_not_closed(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path, [f"filler {i}" for i in range(12)])
    rv.records = s.records = Records(tmp_path / "memory", s.looks)
    oak = rv.records.new("person", 1); rv.records.name(oak, "OAK", "said"); oak.where[f"{s.map.area}|3|0"] = 1
    feed(rv, s, ["PROF. OAK is looking for you."], lead("PROF. OAK is looking for you.", "OAK"))
    assert rv.leads[0]["status"] == "open"
    s.map.pos = (2, 0); rv.step(StubModel([]), s)
    assert rv.leads[0]["status"] == "reached" and rv.leads[0]["reached"]["pos"] == (3, 0)
    assert [l["id"] for l in s.objectives] == ["L1"]  # reached leads stay listed (as reached) until replaced


def test_a_lead_closes_when_its_source_says_something_else_or_the_text_is_read_again(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    s.text_places = [("Mom: go see PROF. OAK.", s.map.area, (0, 0), "UP")]
    e = s.map.edge(s.map.area, (0, 0), "UP"); e.said = "Mom: go see PROF. OAK."
    feed(rv, s, ["Mom: go see PROF. OAK."], lead("go see PROF. OAK.", "OAK"))
    rv.step(StubModel([]), s); assert rv.leads[0]["status"] == "open"
    e.said = "Mom: good luck out there!"; rv.step(StubModel([]), s)
    assert rv.leads[0]["status"] == "closed" and rv.leads[0]["evidence"]["said"] == "Mom: good luck out there!"
    feed(rv, s, ["Find the PC in the room."], lead("Find the PC in the room.", "PC"))
    s.reread.append((s.step + 1, "Find the PC in the\nroom.")); s.step += 1; rv.step(StubModel([]), s)
    assert rv.leads[1]["status"] == "closed" and rv.leads[1]["evidence"]["again"]


def test_the_reviewer_runs_once_per_dialogue_and_never_for_battle_or_seen_text(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    model = StubModel([reply(new=[]), reply(new=[])])
    s.step, s.texts = 1, ["A new text appears."]; rv.step(model, s)
    s.step = 2; rv.step(model, s)  # nothing new
    assert model.calls == 1
    s.step, s.texts = 3, s.texts + ["Wild PIDGEY appeared!"]; s.layouts = {s.view.layout: "battle"}; rv.step(model, s)
    s.step, s.layouts = 4, {}; rv.step(model, s)  # the battle text was seen: back in the world nothing is new
    assert model.calls == 1


def test_leads_survive_a_reload_from_leads_json(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    feed(rv, s, ["Go north to the road."], lead("Go north to the road.", "road"))
    again = Reviewer(tmp_path, "r2")
    assert again.leads == json.loads(json.dumps(rv.leads)) and again.leads[0]["id"] == "L1"


def test_notebook_quests_list_leads_for_the_viewer(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    feed(rv, s, ["Go north to the road."], lead("Go north to the road.", "road"))
    assert rv.quests() == [{"id": "L1", "text": "Go north to the road.", "status": "open", "sort": "instruction", "quote": "Go north to the road."}]


def test_a_run_writes_leads_json_and_the_notebook_quests(tmp_path, monkeypatch):
    monkeypatch.setenv("AVATAR_RUNS", str(tmp_path / "runs"))
    env = fake(monkeypatch)
    model = StubModel([reply(kinds=["floor"])] + [reply(do=1, note="go", expect="view_scrolled")] * 40)
    model.step = 0
    run.play(env, model, tmp_path / "v3_leads", goal="Leave the house.", decisions=5)
    assert json.loads((tmp_path / "v3_leads" / "memory" / "notebook.json").read_text(encoding="utf-8"))["quests"] == []
    assert (tmp_path / "v3_leads" / "memory" / "leads.json").exists()


class Asked:
    """A model that answers with the queued replies and keeps the prompts."""
    def __init__(self, *replies): self.replies, self.prompts = list(replies), []
    def ask(self, system, user, images, schema, role=None, **kw): self.prompts.append(user); return self.replies.pop(0)


def test_the_step_back_makes_the_chosen_untested_items_the_plan_and_the_next_one_sees_how_it_went(tmp_path):
    s = state(tmp_path); rv = Reviewer(tmp_path, "t")
    items = [("frontier", f"go to the frontier {i}", card.Dest("frontier", "a1", (0, i), "UP", ("UP", "DOWN", "LEFT", "RIGHT")[i]), "measured") for i in range(4)]
    model = Asked(reply(stuck_because="Only the north was tried.", **{"try": [2, 9, 2, 4]}))
    rv.stepback(model, s, items)
    assert [t[1] for t in s.plan.items] == ["go to the frontier 1", "go to the frontier 3"] and s.plan.why == "Only the north was tried."
    assert "1. go to the frontier 0" in model.prompts[0] and "4. go to the frontier 3" in model.prompts[0]
    n = s.journal.open(1, "go to the frontier 1", ""); s.journal.close(n, wake="arrived", effects=[], outcome="", key=card.okey("frontier", items[1][2], s), new=[])
    model = Asked(reply(stuck_because="Again.", **{"try": []}))
    rv.stepback(model, s, items[2:])
    assert 'Only the north was tried." -> go to the frontier 1 nothing new; go to the frontier 3 not tried' in model.prompts[0]
    assert [json.loads(l)["kind"] for l in (tmp_path / "review.jsonl").read_text().splitlines()] == ["stepback", "stepback"]


def test_an_instruction_with_no_target_is_told_on_the_card_though_it_is_no_lead(tmp_path):
    rv, s = Reviewer(tmp_path, "r"), state(tmp_path)
    feed(rv, s, ["MOM: It's time to go!"], lead("It's time to go!", "", "instruction"))
    assert s.objectives == [] and s.told == ["It's time to go!"]
