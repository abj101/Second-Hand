import json
from types import SimpleNamespace

from player import intents as mod
from player.intents import DUE_SHOWN, OPEN, Intents

AREA = "GREEN HILL"


def sign(cell, name, text="", area=AREA, ends=()):
    return (area, cell), {"name": name, "ends": list(ends), "text": text or name}


def sensed(tmp_path, signs=(), area=AREA, pos=(10, 10), region=None, areas=None, routes=None, glyphs=None, said=(), readings=(), battle=False, step=1, labels=()):
    areas = areas if areas is not None else {area: SimpleNamespace(name=area, label=None)}
    m = SimpleNamespace(area=area, areas=areas, pos=pos, signs=dict(signs), region=lambda: region, unfound=lambda area=None: {}, boxed=False, labelled=lambda area=None: list(labels),
                        shown={"origin": (2, 3), "glyphs": glyphs or {}}, route=lambda cell: (routes or {}).get(tuple(cell)))
    return SimpleNamespace(map=m, said=list(said), readings=list(readings), battle=battle, step=step, view=SimpleNamespace(layout="open"), layouts={}), Intents(tmp_path / "memory")


def said(text, speaker="", cell=(), area=AREA, pos=(10, 10)):
    return {"text": text, "speaker": speaker, "area": area, "pos": list(pos), "faced_cell": list(cell)}


def low(): return [SimpleNamespace(owner="you", label="health", kind="number", value=(2, 10))]


def events(tmp_path): return [json.loads(l)["event"] for l in (tmp_path / "memory" / "intents.log.jsonl").read_text(encoding="utf-8").splitlines()]


def test_add_keeps_a_known_name_and_logs_the_add(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    i = it.add("arrive", "SEED SHOP", "go into the SEED SHOP", "", "game", 12, s)
    assert i == {"id": 1, "when": "arrive", "on": "SEED SHOP", "then": "go into the SEED SHOP", "line": "", "source": "game", "set": 12, "until": None,
                 "due": None, "shown": 0, "handled": 0, "done": None, "dropped": None, "why": ""}
    assert events(tmp_path) == ["add"]


def test_refuses_empty_unknown_kind_unknown_name_and_the_place_already_here(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")], said=[said("The MAYOR waits.", speaker="")])
    assert it.add("arrive", "", "go there", "", "game", 1, s) is None
    assert it.add("arrive", "SEED SHOP", "", "", "game", 1, s) is None
    assert it.add("smell", "SEED SHOP", "go there", "", "game", 1, s) is None
    assert it.add("arrive", "WIZARD", "go there", "", "game", 1, s) is None
    assert it.add("arrive", "GREEN HILL", "go there", "", "game", 1, s) is None
    assert it.open == []
    assert events(tmp_path) == ["refuse"] * 5


def test_a_name_in_capitals_from_game_text_is_seen_and_arriving_at_it_means_seeing_it(tmp_path):
    s, it = sensed(tmp_path, said=[said("Walk past the GARDEN gate to the SEéD SHOP.")])
    assert it.add("see", "GARDEN", "go there", "", "game", 1, s)["on"] == "GARDEN"
    assert it.add("arrive", "SEéD SHOP", "go in", "", "game", 1, s)["when"] == "see"
    assert it.add("see", "gate", "go there", "", "game", 1, s) is None  # not a name: small letters


def test_names_lists_places_people_and_capitals_of_the_lines_just_read(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP", ends=["RIVER TOWN"])], said=[said("Hi!", speaker="MAYOR")])
    assert it.names(s, ["Bring this to DR.MOSS in RIVER TOWN, ok? It is NO trouble."]) == ["SEED SHOP", "RIVER TOWN", "GREEN HILL", "MAYOR", "DR.MOSS"]


def test_duplicate_updates_the_open_one(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    first = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    again = it.add("arrive", "seed shop", "go into the shop", "a line", "game", 5, s)
    assert again is first and len(it.open) == 1
    assert (first["then"], first["line"], first["set"], first["id"]) == ("go into the shop", "a line", 5, 1)


def test_cap_drops_the_oldest_pending_and_refuses_when_all_are_due(tmp_path):
    names = ["ALPHA SHOP", "BETA DEN", "GAMMA HALL", "DELTA YARD", "OMEGA PORT", "ZETA MILL"]
    s, it = sensed(tmp_path, signs=[sign((3 + k, 3), n) for k, n in enumerate(names)])
    for k, n in enumerate(names[:OPEN]): it.add("arrive", n, f"go there {k}", "", "game", k + 1, s)
    it.add("arrive", names[5], "go there 5", "", "game", 9, s)
    assert [i["on"] for i in it.open][0] == "BETA DEN" and len(it.open) == OPEN
    assert it.open[-1]["on"] == "ZETA MILL"
    assert "drop" in events(tmp_path) and json.loads((tmp_path / "memory" / "intents.log.jsonl").read_text().splitlines()[-2])["intent"]["why"] == "cap"
    for i in it.open: i["due"] = 1
    assert it.add("arrive", "ALPHA SHOP", "go there", "", "game", 10, s) is None and len(it.open) == OPEN


def test_arrive_fires_when_the_sign_split_or_the_area_name_is_here(tmp_path):
    areas = {AREA: SimpleNamespace(name=AREA, label=None), "a2": SimpleNamespace(name="SEED SHOP", label=None)}
    s, it = sensed(tmp_path, areas=areas)
    i = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    it.tick(s); assert i["due"] is None
    s.map.region = lambda: "SEED SHOP"
    it.tick(s); assert i["due"] == 1
    s.map.region = lambda: None; s.map.area = "a2"
    assert it.fires(i, s) is True  # the area's own name, with no sign split


def test_arrive_does_not_fire_off_the_world_screen(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    i = it.add("arrive", "SEED SHOP", "go there", "", "game", 1, s)
    s.map.region = lambda: "SEED SHOP"; s.map.boxed = True  # a full picture screen, not a place
    assert it.fires(i, s) is False


def test_see_fires_inside_the_window_and_not_outside(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((15, 13), "OLD TREE")], pos=(10, 10))
    i = it.add("see", "OLD TREE", "touch it", "", "game", 1, s)
    assert it.fires(i, s) is True  # dx 5, dy 3
    s.map.signs = dict([sign((16, 13), "OLD TREE")])  # dx 6: out
    assert it.fires(i, s) is False
    s.map.signs = dict([sign((10, 15), "OLD TREE")])  # dy 5: out
    assert it.fires(i, s) is False


def test_see_fires_from_a_said_record_that_names_the_person(tmp_path):
    s, it = sensed(tmp_path, said=[said("Hello there.", speaker="ELDER VANE", cell=(12, 10))])
    i = it.add("see", "ELDER VANE", "ask about the map", "", "game", 1, s)
    assert it.fires(i, s) is True
    s.said = [said("Hello there.", speaker="ELDER VANE", cell=(40, 40))]
    assert it.fires(i, s) is False


def test_meter_low_fires_below_the_bar_and_only_then(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")], readings=low())
    i = it.add("meter_low", "SEED SHOP", "go to the shop and rest", "", "game", 1, s)
    assert it.fires(i, s) is True
    s.readings = [SimpleNamespace(owner="you", label="health", kind="number", value=(8, 10))]
    assert it.fires(i, s) is False
    s.readings = []
    assert it.fires(i, s) is False


def test_due_lines_show_the_where_line_with_mark_and_steps(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((13, 10), "SEED SHOP")], glyphs={(13, 10): "B"}, routes={(13, 10): ["RIGHT", "RIGHT", "RIGHT"]}, region=None)
    it.add("arrive", "SEED SHOP", "go into the SEED SHOP", "", "game", 12, s)
    s.map.region = lambda: "SEED SHOP"
    it.tick(s)
    assert it.lines(s) == ["Reminder you set at decision 12 (when you arrive in SEED SHOP), now due: go into the SEED SHOP",
                           'Where it is: "SEED SHOP" was read at (11,7), mark B; 3 steps away.', mod.ANSWER_LINE]


def test_where_line_without_a_route_has_no_steps_clause(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((13, 10), "SEED SHOP")])
    s.map.route = lambda cell: None
    i = it.add("see", "SEED SHOP", "go in", "", "game", 1, s)
    it.tick(s)
    assert it.lines(s)[1] == 'Where it is: "SEED SHOP" was read at (11,7).' and i["shown"] == 1


def test_pending_lines_show_only_when_nothing_is_due(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    it.tick(s)
    assert it.lines(s) == ["For later (not due yet): when you arrive in SEED SHOP, go in"]
    s.map.region = lambda: "SEED SHOP"; it.tick(s)
    assert it.lines(s)[0].startswith("Reminder you set at decision 1")


def test_a_battle_shows_and_ticks_only_meter_intents(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    arrive = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    s.map.region = lambda: "SEED SHOP"; s.battle = True
    it.tick(s)
    assert arrive["due"] is None and arrive["shown"] == 0 and it.lines(s) == [] and not it.showing_due(s)
    meter = it.add("meter_low", "SEED SHOP", "rest at the shop", "", "game", 2, s)
    s.readings = low(); it.tick(s)
    assert it.lines(s)[0] == "Reminder you set at decision 2 (when your health is low), now due: rest at the shop"
    assert meter["shown"] == 1 and it.showing_due(s)


def test_due_lines_are_newest_first_and_at_most_two(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP"), sign((12, 10), "OLD TREE")], readings=low())
    it.add("meter_low", "SEED SHOP", "rest there", "", "game", 1, s)
    it.add("arrive", "SEED SHOP", "go in", "", "game", 2, s)
    it.add("see", "OLD TREE", "touch it", "", "game", 3, s)
    s.map.region = lambda: "SEED SHOP"
    it.tick(s)
    reminders = [l for l in it.lines(s) if l.startswith("Reminder")]
    assert len(reminders) == DUE_SHOWN
    assert reminders[0].startswith("Reminder you set at decision 3 (when OLD TREE is in sight)")
    assert reminders[1].startswith("Reminder you set at decision 2 (when you arrive in SEED SHOP)")


def test_a_due_line_is_never_dropped_for_age(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    i = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    s.map.region = lambda: "SEED SHOP"
    for n in range(30):
        s.step = n + 2; it.tick(s)
    assert it.open == [i] and i["shown"] == 30 and i["dropped"] is None


def test_handle_done_closes_the_first_due_line_shown_and_not_yet_keeps_it(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")], readings=low())
    it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    it.add("meter_low", "SEED SHOP", "rest there", "", "game", 2, s)
    s.map.region = lambda: "SEED SHOP"
    it.tick(s)
    assert it.handle(5, "not yet")["when"] == "meter_low" and len(it.open) == 2 and it.open[1]["handled"] == 1
    it.tick(s)
    closed = it.handle(6, "done")
    assert closed["when"] == "meter_low" and closed["done"] == 6 and [i["when"] for i in it.open] == ["arrive"]
    assert events(tmp_path)[-1] == "done"


def test_handle_doing_it_now_keeps_the_reminder_and_counts_it(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    i = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    s.map.region = lambda: "SEED SHOP"
    it.tick(s)
    assert it.handle(3, "doing it now") is i and i["handled"] == 1 and it.open == [i]
    assert it.handle(3, "maybe") is None
    it.tick(s)
    assert it.handle(4, "done") is i and it.open == [] and i["done"] == 4 and events(tmp_path)[-1] == "done"


def test_an_until_that_is_its_own_trigger_is_dropped_so_only_done_ends_it(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    i = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s, until={"when": "arrive", "on": "seed shop"})
    assert i["until"] is None
    s.map.region = lambda: "SEED SHOP"
    for step in (1, 2, 3): s.step = step; it.tick(s)
    assert i["due"] == 1 and i in it.open


def test_until_at_another_place_closes_a_due_intent_once_that_place_is_reached(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    i = it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s, until={"when": "arrive", "on": "RIVER TOWN"})
    s.map.region = lambda: "SEED SHOP"; it.tick(s)
    assert i["due"] == 1 and i["done"] is None
    s.map.region = lambda: "RIVER TOWN"; s.step = 2; it.tick(s)
    assert it.open == [] and i["done"] == 2


def test_meter_ok_closes_a_meter_low_reminder_once_health_is_back(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")], readings=low())
    i = it.add("meter_low", "SEED SHOP", "rest at the shop", "", "game", 1, s, until={"when": "meter_ok", "on": ""})
    it.tick(s)
    assert i["due"] == 1 and i["done"] is None
    s.readings = [SimpleNamespace(owner="you", label="health", kind="number", value=(8, 10))]
    s.step = 2; it.tick(s)
    assert it.open == [] and i["done"] == 2 and i["why"] == "until"


def test_a_pending_meter_low_is_not_closed_by_meter_ok_while_health_is_fine(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")], readings=[SimpleNamespace(owner="you", label="health", kind="number", value=(8, 10))])
    i = it.add("meter_low", "SEED SHOP", "rest at the shop", "", "game", 1, s, until={"when": "meter_ok", "on": ""})
    it.tick(s)
    assert it.open == [i] and i["done"] is None and i["due"] is None


def test_a_line_copied_word_for_word_is_refused(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    assert it.add("arrive", "SEED SHOP", "go into the SEED SHOP", "Go into the SEED SHOP, now!", "game", 1, s) is None
    assert json.loads((tmp_path / "memory" / "intents.log.jsonl").read_text(encoding="utf-8").splitlines()[-1])["intent"]["why"] == "copied"
    assert it.add("arrive", "SEED SHOP", "go into the SEED SHOP", "", "game", 1, s) is not None


def test_a_note_shows_only_in_its_place_is_deduplicated_and_saved(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    it.note("SEED SHOP", "a shop: rope", "line", 1, s)
    it.note("seed shop", "a shop: rope and oil", "line2", 2, s)
    assert len(it.notes) == 1 and it.notes[0]["then"] == "a shop: rope and oil" and it.notes[0]["set"] == 2
    assert it.lines(s) == []
    s.map.region = lambda: "SEED SHOP"
    assert it.lines(s) == ["Note about SEED SHOP (you were told at decision 2): a shop: rope and oil"]
    it.save()
    assert json.loads((tmp_path / "memory" / "intents.json").read_text(encoding="utf-8"))["notes"] == it.notes


def test_the_answer_line_sits_under_the_first_due_reminder(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    s.map.region = lambda: "SEED SHOP"; it.tick(s)
    assert it.lines(s)[-1].startswith('Answer "reminder": "carried out')


def test_summary_and_save(tmp_path):
    s, it = sensed(tmp_path, signs=[sign((3, 3), "SEED SHOP")])
    it.add("arrive", "SEED SHOP", "go in", "", "game", 1, s)
    assert it.summary() == {"open": 1, "due": 0}
    it.save()
    saved = json.loads((tmp_path / "memory" / "intents.json").read_text(encoding="utf-8"))
    assert [i["on"] for i in saved["open"]] == ["SEED SHOP"] and saved["notes"] == []


def test_refuses_a_one_word_instruction_and_the_players_own_names_but_not_a_name_said_often(tmp_path):
    texts = [said(f"The GROVE is fine {n}.") for n in range(4)] + [said("Meet the MAYOR at the GATE.")]
    s, it = sensed(tmp_path, said=texts)
    s.name = "ROBIN"
    s.readings = [SimpleNamespace(owner="you", label="name", kind="name", value="SPROUT")]
    it.tick(s)
    assert it.add("see", "MAYOR", "Go!", "", "game", 1, s) is None
    assert it.add("see", "SPROUT", "talk to it", "", "game", 1, s) is None
    assert it.add("see", "GROVE", "walk to it", "", "game", 1, s)["on"] == "GROVE"  # a name said in many texts is the one that matters most (PROF.OAK in vb4_1), not noise
    assert it.add("see", "MAYOR", "talk to the mayor", "", "game", 1, s)["on"] == "MAYOR"
    whys = [json.loads(l)["intent"]["why"] for l in (tmp_path / "memory" / "intents.log.jsonl").read_text(encoding="utf-8").splitlines() if json.loads(l)["event"] == "refuse"]
    assert whys == ["no instruction", "own name"]



def plate(cell, label): return (cell, label, f"look {label}")


def test_see_fires_on_a_written_name_in_the_window_and_points_at_its_mark(tmp_path):
    s, it = sensed(tmp_path, labels=[plate((15, 13), "MART")], glyphs={(15, 13): "n1"}, routes={(15, 13): ["RIGHT"]})
    i = it.add("see", "MART", "go in", "", "game", 1, s)
    assert i is not None and it.fires(i, s) is True
    it.tick(s)
    assert it.lines(s)[1] == 'Where it is: "MART" was read at (13,10), mark n1; 1 steps away.'
    s.map.labelled = lambda area=None: [plate((30, 30), "MART")]
    assert it.fires(i, s) is False


def test_a_note_gets_the_location_line_for_the_written_name(tmp_path):
    s, it = sensed(tmp_path, labels=[plate((15, 13), "MART")], glyphs={(15, 13): "n1"}, routes={(15, 13): ["RIGHT", "RIGHT", "RIGHT"]})
    it.note(AREA, "has a POKéMON MART", "line", 1, s)
    assert it.lines(s) == [f"Note about {AREA} (you were told at decision 1): has a POKéMON MART",
                           "  MART is written on the map at n1, 3 steps away."]


def test_a_note_has_no_location_line_without_labels(tmp_path):
    s, it = sensed(tmp_path, glyphs={(15, 13): "n1"})
    it.note(AREA, "has a POKéMON MART", "line", 1, s)
    assert it.lines(s) == [f"Note about {AREA} (you were told at decision 1): has a POKéMON MART"]


def test_a_pending_errand_about_somebody_says_where_they_last_spoke_and_what_leads_there(tmp_path):
    rec = said("OAK: Take this.", speaker="OAK", area="a5") | {"step": 30}
    s, it = sensed(tmp_path, said=[rec])
    s.map.exits = lambda area=None: [SimpleNamespace(area=AREA, pos=(4, 4), to_area="a5")]
    s.map.region = lambda area=None, pos=None: "OLD TOWN"
    it.add("see", "OAK", "give him the parcel", "", "game", 31, s)
    assert '  Last met: OAK spoke in a5 (a room entered from OLD TOWN) at decision 30; {"do":"explore","place":"a5"} goes there.' in it.lines(s)


def test_somebody_else_saying_the_name_is_not_seeing_them(tmp_path):
    s, it = sensed(tmp_path, said=[said("Say hi to OAK for me!") | {"faced": "person"}])
    assert it._cells(s, "OAK") == []
    s.said.append(said("OAK: Ah, my parcel!", speaker="OAK", cell=(11, 10)))
    assert it._cells(s, "OAK") == [(11, 10)]


def test_a_pending_errand_about_somebody_is_the_first_way_on(tmp_path):
    s, it = sensed(tmp_path, said=[said("OAK: Take this.", speaker="OAK", area="a5") | {"step": 30}])
    s.map.exits = lambda area=None: [SimpleNamespace(area=AREA, pos=(4, 4), to_area="a5")]
    s.map.region = lambda area=None, pos=None: "OLD TOWN"
    it.add("see", "OAK", "give him the parcel", "", "game", 31, s)
    assert it.ways(s) == ["explore a5: where OAK last spoke (a room entered from OLD TOWN); your errand: give him the parcel"]


def test_a_title_in_the_errand_still_matches_the_shorter_speaker_tag(tmp_path):
    s, it = sensed(tmp_path, said=[said("OAK: Here you go.", speaker="OAK", cell=(11, 10))])
    assert it._cells(s, "PROF.OAK") == [(11, 10)]


def test_where_somebody_spoke_long_ago_is_not_seeing_them_now(tmp_path):
    s, it = sensed(tmp_path, said=[said("OAK: Wait!", speaker="OAK", cell=(11, 10)) | {"at": 12}], step=108)
    assert it._cells(s, "OAK") == []


def test_coming_back_to_the_room_somebody_last_spoke_in_makes_the_errand_about_them_due(tmp_path):
    s, it = sensed(tmp_path, said=[said("OAK: Hi.", speaker="OAK", area="a5") | {"at": 3}], area="a4", step=40)
    i = it.add("see", "OAK", "give him the parcel", "", "game", 40, s)
    s.map.visits = [(10, "a5"), (20, "a4")]; assert not it.fires(i, s)
    s.map.area, s.map.visits = "a5", [(10, "a5"), (20, "a4"), (41, "a5")]; assert it.fires(i, s)


def test_a_due_errand_about_somebody_points_at_where_they_last_spoke_in_this_room(tmp_path):
    s, it = sensed(tmp_path, said=[said("OAK: Hi.", speaker="OAK", cell=(3, 2)) | {"at": 3}], step=40)
    i = it.add("see", "OAK", "give him the parcel", "", "game", 40, s); i["due"] = 40
    w = it._where(s, i)
    assert "OAK last spoke at decision" in w and "when you pressed A facing" in w and "has said nothing since it fell due" in w  # where he answered A is measured: the line points there
    assert "next to it now" not in w
    s.map.pos = (3, 3); assert "You stand next to it now (UP of you)" in it._where(s, i)  # beside it: said so, with the way to face
    s.said[0]["faced_cell"] = []
    assert "OAK last spoke in this room" in it._where(s, i)  # spoke by himself: where he stands is not known


def test_a_due_errand_offers_checking_where_its_somebody_last_answered_a(tmp_path):
    s, it = sensed(tmp_path, said=[said("OAK: Hi.", speaker="OAK", cell=(3, 2)) | {"at": 3}], step=40, glyphs={(3, 2): "!4"})
    i = it.add("see", "OAK", "give him the parcel", "", "game", 40, s); i["due"] = 40
    assert it.ways(s)[0] == "check !4: where OAK last answered when you pressed A; your errand: give him the parcel"  # E11: 42/42 replays went there
