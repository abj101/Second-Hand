"""What each look turned out to be: a press outranks the model's guess, and one run's learning is there for the next."""
from types import SimpleNamespace

from PIL import Image

from player import act, card, teacher
from player.map import Map
from player.things import KINDS, Things
from tests.player.screens import FLOOR, Script, sensed, view
from tests.player.test_map import Looks, room

SIGN = {(x, 1): "SIGN" for x in (-4, -2, 0, 2, 4)}


def test_a_press_outranks_the_guess():
    k = Things()
    assert (k.rank("X"), k.asks("X")) == (2, 0)
    k.name("X", "plant or tree"); assert k.rank("X") is None and k.asks("X") == 1
    k.did("X", "text", "ROUTE 1\nPALLET TOWN"); assert k.rank("X") == 0 and k.words("X") == 'one like it showed a text 1 of 1 times, last "ROUTE 1 PALLET TOWN"'
    k.name("Y", "person or creature"); assert k.rank("Y") == 1
    k.did("Y", "none"); assert k.rank("Y") == 3
    k.did("Y", "none"); assert k.rank("Y") is None


def test_a_look_is_named_from_two_places_and_sign_stays():
    k = Things(); k.name("X", "ground or path", "v1"); assert (k.asks("X"), k.readable("X")) == (1, False)
    k.name("X", "door or entrance", "v2"); assert (k.rows["X"]["kind"], k.asks("X"), k.readable("X")) == ("door or entrance", None, True)
    k.name("X", "sign or notice", "v3"); assert k.asks("X") is None and k.rank("X") == 1 and k.readable("X")
    k.did("X", "none"); assert not k.readable("X") and k.words("X") == "looks like: sign or notice; one like it showed nothing"


def test_the_same_words_in_two_places_are_known_and_a_sign_or_an_item_never_is():
    k = Things(); k.did("BOOKS", "text", "Crammed full!", (0, 0)); assert k.rank("BOOKS") == 0
    k.did("BOOKS", "text", "Crammed full!", (0, 0)); assert k.rank("BOOKS") == 0  # the same one again says nothing about the others
    k.did("BOOKS", "text", "Crammed full!", (1, 0)); assert k.rank("BOOKS") is None
    for at, said in (((0, 0), "ROUTE 1"), ((5, 0), "ROUTE 2"), ((9, 0), "ROUTE 2")): k.did("SIGN", "text", said, at)
    k.name("BALL", "item or container"); [k.did("BALL", "text", "a ball", (x, 0)) for x in (0, 1)]
    assert k.rank("SIGN") == k.rank("BALL") == 0


def test_exploring_checks_what_it_comes_by_once_and_not_what_is_off_the_screen(tmp_path, monkeypatch):
    s = sensed(tmp_path); a = act._Act(None, s); todo = [(0, 2, (1, 0), "SIGN", None), (1, 3, (2, 0), "MAN", "t1"), (0, 9, (9, 0), "SIGN", None), (2, 1, (0, 1), "ODD", None)]; s.map.pos = (0, 0)
    monkeypatch.setattr(s.map, "to_try", lambda area=None: todo)
    tried = []; monkeypatch.setattr(a, "check", lambda at: tried.append(at))
    assert a.sweep(lambda: None) == "done" and tried == [(0, 1), (1, 0), (2, 0)]  # nearest first; what is not known yet is tried too (found out by trying, not by its look); the far sign is left
    assert a.sweep(lambda: None) == "done" and len(tried) == 3
    todo[:] = [(1, 2, (1, 2), "MAN TURNED", "t2"), (1, 4, (-4, -2), "WOMAN", "t3")]; a.sweep(lambda: None); assert tried[3:] == [(-4, -2)]  # near where it talked to the man: likely he, turned


def test_what_one_run_learned_is_there_for_the_next_and_two_runs_add_up(tmp_path):
    path = tmp_path / "things" / "game.json"; a, b = Things(path), Things(path)
    a.did("X", "text", "HI"); b.did("X", "text", "YO"); b.name("Z", "water"); a.save(); b.save(); a.save()
    c = Things(path)
    assert c.rows["X"] == {"text": 2, "said": "YO"} and c.rank("Z") is None and not c.tried
    path.write_text("broken", encoding="utf-8"); assert Things(path).rows == {}


def test_a_look_that_answered_once_is_a_thing_to_try_wherever_it_stands_and_however_many(tmp_path):
    m = Map(tmp_path, looks=Looks(walls=["SIGN"])); m.see(room(SIGN), 0)
    assert not m.to_try()  # five alike, nothing known: part of the scenery
    m.known.did("SIGN", "text", "HELLO")
    assert [(r, n, at) for r, n, at, _, _ in m.to_try()] == [(0, 1, (0, 1)), (0, 3, (-2, 1)), (0, 3, (2, 1)), (0, 5, (-4, 1)), (0, 5, (4, 1))]
    m.edge(m.area, (0, 0), "DOWN").asked["text"] += 1
    assert (0, 1) not in [t[2] for t in m.to_try()] and len(m.leads(m.area)["things"]) == 4  # read already
    m.ascii(); lines = card.to_check(m)
    assert len(lines) == 2 and lines[1].endswith('3 steps away: one like it showed a text 1 of 1 times, last "HELLO"; 3 more alike')


def test_scenery_is_no_mark_and_an_unnamed_look_is_a_question(tmp_path):
    m = Map(tmp_path, looks=Looks(walls=["ODD"])); m.see(room({(0, 1): "ODD"}), 0)
    m.areas[m.area].tiles[(0, 1)] = Image.new("L", (16, 16), 90)
    assert m.to_name() == [((0, 1), "ODD")] and "*1" in m.ascii() and m.close_up((0, 1)).getpixel((40, 40)) == 90 and m.close_up((0, 1)).getpixel((5, 5)) == 0
    m.known.name("ODD", "building part"); m.asked_at.add((m.area, (0, 1)))  # this place was asked about
    assert not m.to_name() and not m.to_try() and "*1" not in m.ascii()


def test_check_goes_beside_the_thing_presses_a_once_and_learns(tmp_path, monkeypatch):
    s = sensed(tmp_path); s.map.shown = {"origin": (0, 0), "marks": {"*1": (0, -1)}, "exits": {}}
    look = s.view.cells[3][4]
    env = Script(s, [view()] * 3, ["blocked", "none"]).patch(monkeypatch)
    (text, wake, line), = act.run_actions(env, s, [{"do": "check", "mark": "*1"}])
    assert env.pressed == ["UP", "A"] and "nothing" in line and s.map.known.rows[look]["none"] == 1
    assert act.run_actions(env, s, [{"do": "check", "mark": "*9"}])[0][2] == "check *9: no mark *9 on the map"


def test_a_thing_above_the_player_is_learned_under_its_own_picture_not_the_one_the_head_covers(tmp_path):
    m = Map(tmp_path, looks=Looks(walls=["SIGN"])); m.see(room({(1, -1): "SIGN"}), 0); m.moved("RIGHT", "moved", room({(1, -1): "SIGN"}, (1, 0)), 1)
    covered = room({(1, -1): "SIGN"}, (1, 0)); covered.cells[3][4] = "SIGN UNDER A HEAD"; m.see(covered, 2)
    assert m.faced((1, 0), "UP") == "SIGN"


def test_the_close_up_shows_the_boxed_cell_and_an_answer_off_the_list_is_no_name():
    seen = []
    def model(reply): return SimpleNamespace(ask=lambda sy, u, images, schema, **k: seen.append(images[0]) or SimpleNamespace(data=reply))
    frame = Image.new("L", (80, 80)); frame.paste(90, (32, 32, 48, 48))
    assert teacher.name_thing(model({"looks": "a board", "kind": KINDS[0], "text": ""}), frame) == (KINDS[0], "")
    assert teacher.name_thing(model({"kind": "dragon", "text": "MART"}), frame) == ("", "") and teacher.name_thing(model(None), frame) == ("", "")
    assert seen[0].size == (640, 640) and seen[0].getpixel((320, 320)) == (90, 90, 90) and seen[0].getpixel((10, 10)) == (0, 0, 0)


def test_a_written_name_in_the_tile_is_a_label_kept_once_and_a_single_letter_is_none(tmp_path):
    frame = Image.new("L", (80, 80))
    def model(text): return SimpleNamespace(ask=lambda *a, **k: SimpleNamespace(data={"looks": "plate", "kind": KINDS[0], "text": text}))
    assert teacher.name_thing(model(" MART "), frame) == (KINDS[0], "MART") and teacher.name_thing(model("A"), frame) == (KINDS[0], "")
    path = tmp_path / "game.json"; k = Things(path)
    k.name("PLATE", KINDS[0], "v1", "MART"); k.name("PLATE", KINDS[0], "v2", "POKE"); assert k.label("PLATE") == "MART" and k.label("NONE") == ""
    k.save(); assert Things(path).label("PLATE") == "MART" and Things(path).rows["PLATE"]["views"] == ["v1", "v2"]


def test_a_look_named_before_text_was_asked_is_asked_once_more():
    t = Things()
    t.rows["old"] = {"kind": "building part", "views": ["a", "b"]}
    assert t.asks("old") == 0
    t.name("old", "building part", "c", "MART")
    assert t.asks("old") is None and t.label("old") == "MART"
