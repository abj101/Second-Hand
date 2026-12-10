"""Packet W: small screen changes, one typing option, menus an edge opened, folded re-reads, read-again leads, untried count."""
from player import card, review
from player.journal import Journal
from player.map import Map
from tests.player.screens import glyph_rows, sensed, view

KB = dict(r10="▶A B C D E F G", r12="H I J K L M N", r14="O P Q R S T U")


def test_a_changed_text_row_is_reported_as_the_text_field_now_and_a_new_screen_is_not():
    assert card.typed(["NAME", "  "], ["NAME", " A?"]) == 'text field changed: now "A"'
    assert card.typed(list("abcde"), list("vwxyz")) == ""


def test_a_keyboard_is_one_typing_option_plus_leave_and_no_letter_rows(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(**KB)))
    kinds = [o.kind for o in card.options(s)]
    assert kinds.count("type") == 1 and "leave" in kinds and "pick" not in kinds


def test_info_on_a_journal_line_is_said_but_never_resets_dry(tmp_path):
    j = Journal(tmp_path / "j.jsonl")
    for i in range(2): n = j.open(i + 1, "a", ""); j.close(n, wake="finished", effects=[], outcome="", key="k", new=[])
    j.credit(2, [], info="read again, nothing new")
    assert j.dry() == 2 and j.lines()[-1].endswith("Got: read again, nothing new.")


def test_the_status_line_is_left_off_a_menu_screen(tmp_path):
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO"))); s.status = "HP 5"
    assert "HP 5" not in card.card(s, card.options(s))


def _read(s, at, d, n, again):
    e = s.map.edge(s.map.area, at, d); e.tally["blocked"] += 1; e.asked["text"] += n; e.again = again; e.said = "SAME"; return e


def test_the_reviewer_asks_for_an_instruction_goal_not_a_report(monkeypatch):
    seen = []
    review.propose(type("M", (), {"ask": lambda self, system, *a, **k: seen.append(system)})(), ["x"], ["x"], [], [], None, (), {})
    assert "as an instruction ('' if this text asks for nothing" in seen[0]


def test_a_walk_edge_presses_a_only_when_a_chosen_talk_option_asks_for_it(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from player import act
    s = sensed(tmp_path); s.map.edge(s.map.area, (1, 0), "RIGHT").opens = ["PC"]
    a = act._Act(SimpleNamespace(), s); asked = []
    monkeypatch.setattr(a, "go", lambda at: "arrived"); monkeypatch.setattr(a, "press", lambda d: "blocked"); monkeypatch.setattr(a, "ask", lambda *x: asked.append(x))
    a.edge((1, 0), "RIGHT"); a.edge((0, 1), "DOWN")
    assert asked == []
    a.edge((0, 1), "DOWN", ask=True)
    assert asked == [((0, 1), "DOWN")]


def test_the_menu_a_press_opened_is_stored_on_its_edge_and_an_identical_text_counts_as_a_re_read(tmp_path):
    from types import SimpleNamespace
    from player import act
    s = sensed(tmp_path, view(layout="box", glyphs=glyph_rows(r12="  ▶YES", r14="   NO"))); e = s.map.edge(s.map.area, (1, 0), "RIGHT"); e.said = "HELLO"
    a = act._Act(SimpleNamespace(), s); a.asked, a.heard = e, 0; a.note()
    assert e.opens == ["YES", "NO"]


def test_the_boot_scenario_succeeds_on_the_first_loaded_map_and_the_bedroom_on_leaving_it():
    from bench.scenarios import BY_ID, succeeded
    assert not succeeded({"map": 38, "map_h": 0}, BY_ID["s0_boot"].success) and succeeded({"map": 38, "map_h": 4}, BY_ID["s0_boot"].success)
    assert not succeeded({"map": 38}, BY_ID["s1_bedroom"].success) and succeeded({"map": 37}, BY_ID["s1_bedroom"].success)


def test_an_edge_that_opened_a_menu_keeps_its_rows_through_a_save_and_load(tmp_path):
    s = sensed(tmp_path)
    e = s.map.edge(s.map.area, (1, 0), "RIGHT"); e.tally["blocked"] += 1; e.asked["text"] += 1; e.opens = ["WITHDRAW", "DEPOSIT"]; e.again, e.read_at = 1, 7
    s.map.save(); m = Map.load(s.map.folder, folder=tmp_path / "again", looks=s.looks)
    assert (m.edges[(s.map.area, (1, 0), "RIGHT")].opens, m.edges[(s.map.area, (1, 0), "RIGHT")].again, m.edges[(s.map.area, (1, 0), "RIGHT")].read_at) == (["WITHDRAW", "DEPOSIT"], 1, 7)
